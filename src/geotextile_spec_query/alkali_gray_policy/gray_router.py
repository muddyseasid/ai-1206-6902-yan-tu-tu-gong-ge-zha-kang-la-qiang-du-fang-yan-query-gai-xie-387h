"""查询级耐碱词典灰度选流：确定性哈希分桶决定哪些查询先用新版。

设计要点
--------
- 同一查询标识（``query_id`` 优先，否则原始检索串）在任意进程/重启后得到同一桶，
  因此灰度选流可复现、可审计，不依赖随机数或调用方手工传桶。
- 分桶与灰度百分比共同决定路由：``bucket < gray_pct`` 进入新版灰度，其余查询
  复现上一稳定基线版本（旧版可通过版本快照/回切复现）。
- 人工禁令是独立于词典版本的最高生效层，路由器只决定“词典版本”，绝不决定
  人工禁令是否生效；人工层在两条路由上都参与仲裁。
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .contracts import GrayRoute, GrayRouteDecision


DEFAULT_ROUTER_SALT = "geogrid-alkali-gray-route-v1"


class QueryGrayRouter:
    """按查询身份稳定分桶的灰度选流路由器。"""

    def __init__(self, salt: str = DEFAULT_ROUTER_SALT) -> None:
        self._salt = salt

    @staticmethod
    def bucket_for_query(query_key: str, salt: str = DEFAULT_ROUTER_SALT) -> int:
        """返回 ``[0, 99]`` 的确定性分桶值。"""
        raw = f"{salt}|{query_key or ''}".encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        return int(digest[:8], 16) % 100

    def resolve_bucket(self, query_key: str, gray_bucket: Optional[int] = None) -> int:
        """显式桶优先（兼容既有调用），否则按查询身份哈希派生。"""
        if gray_bucket is None:
            return self.bucket_for_query(query_key, self._salt)
        return int(gray_bucket) % 100

    def decide(
        self,
        query_key: str,
        gray_pct: int,
        mode: str = "CANARY",
        gray_bucket: Optional[int] = None,
        force_route: Optional[str] = None,
    ) -> GrayRouteDecision:
        """对单条查询作出选流裁决。

        :param query_key: 查询稳定标识（query_id 或规范化前原文）。
        :param gray_pct: 当前生效灰度百分比 ``[0, 100]``。
        :param mode: 词典发布状态机模式（BASELINE/CANARY/ROLLBACK）。
        :param gray_bucket: 调用方显式分桶；缺省时由 ``query_key`` 哈希派生。
        :param force_route: 运维强制路由（``NEW_CANARY``/``BASELINE_FALLBACK`` 等），
            用于全量复现旧版或紧急指定新版，仍不影响人工禁令层级。
        """
        pct = max(0, min(100, int(gray_pct)))
        bucket = self.resolve_bucket(query_key, gray_bucket)
        mode_raw = str(mode or "BASELINE").upper()

        if force_route is not None:
            route = GrayRoute(str(force_route))
            use_new = route in {
                GrayRoute.NEW_CANARY,
                GrayRoute.FULL_RELEASE,
                GrayRoute.ROLLBACK_CURRENT,
                GrayRoute.BASELINE_STABLE,
            } and route is not GrayRoute.BASELINE_FALLBACK
            return GrayRouteDecision(
                query_key=query_key,
                bucket=bucket,
                gray_pct=pct,
                route=route,
                use_new_version=use_new,
                reason=f"FORCED_ROUTE:{route.value}",
                threshold=pct,
            )

        if mode_raw == "CANARY":
            if pct <= 0:
                route = GrayRoute.BASELINE_FALLBACK
                reason = "CANARY_PCT_ZERO_FALLBACK_BASELINE"
                use_new = False
            elif pct >= 100 or bucket < pct:
                route = GrayRoute.NEW_CANARY
                reason = f"BUCKET_{bucket}_LT_PCT_{pct}_USE_NEW_CANARY"
                use_new = True
            else:
                route = GrayRoute.BASELINE_FALLBACK
                reason = f"BUCKET_{bucket}_GE_PCT_{pct}_REPRODUCE_BASELINE"
                use_new = False
            return GrayRouteDecision(
                query_key=query_key,
                bucket=bucket,
                gray_pct=pct,
                route=route,
                use_new_version=use_new,
                reason=reason,
                threshold=pct,
            )

        if mode_raw == "BASELINE":
            if pct >= 100:
                route = GrayRoute.FULL_RELEASE
                reason = "PROMOTED_FULL_RELEASE_ALL_QUERIES_NEW"
                use_new = True
            else:
                route = GrayRoute.BASELINE_STABLE
                reason = "STABLE_BASELINE_NO_CANARY"
                use_new = True
            return GrayRouteDecision(
                query_key=query_key,
                bucket=bucket,
                gray_pct=pct,
                route=route,
                use_new_version=use_new,
                reason=reason,
                threshold=pct,
            )

        if mode_raw == "ROLLBACK":
            route = GrayRoute.ROLLBACK_CURRENT
            reason = "ROLLBACK_ACTIVE_RULES_APPLIED"
            return GrayRouteDecision(
                query_key=query_key,
                bucket=bucket,
                gray_pct=pct,
                route=route,
                use_new_version=True,
                reason=reason,
                threshold=pct,
            )

        # 未知模式按安全侧处理：使用当前生效版本但记录原因。
        return GrayRouteDecision(
            query_key=query_key,
            bucket=bucket,
            gray_pct=pct,
            route=GrayRoute.BASELINE_STABLE,
            use_new_version=True,
            reason=f"UNKNOWN_MODE_{mode_raw}_USE_ACTIVE",
            threshold=pct,
        )

    # 语义别名，便于编排层与评测调用。
    def route_query(
        self,
        query_key: str,
        gray_pct: int,
        mode: str = "CANARY",
        gray_bucket: Optional[int] = None,
        force_route: Optional[str] = None,
    ) -> GrayRouteDecision:
        return self.decide(query_key, gray_pct, mode, gray_bucket, force_route)

    def partition(
        self,
        queries: Sequence[Any],
        gray_pct: int,
        mode: str = "CANARY",
    ) -> Dict[str, List[Dict[str, Any]]]:
        """批量划分查询：``queries`` 元素可为字符串或含 query_id/query/gray_bucket 的字典。"""
        new_route: List[Dict[str, Any]] = []
        old_route: List[Dict[str, Any]] = []
        for item in queries:
            if isinstance(item, str):
                key, bucket, ref = item, None, item
            else:
                ref = dict(item)
                key = str(ref.get("query_id") or ref.get("query_key") or ref.get("query") or "")
                bucket = ref.get("gray_bucket")
                bucket = int(bucket) if bucket is not None else None
            decision = self.decide(key or str(ref), gray_pct, mode, bucket)
            row = {"query_ref": ref, **decision.to_dict()}
            if decision.use_new_version:
                new_route.append(row)
            else:
                old_route.append(row)
        return {"new_version": new_route, "baseline_reproduction": old_route}

    def select_new_version_queries(
        self,
        queries: Iterable[Any],
        gray_pct: int,
        mode: str = "CANARY",
    ) -> List[GrayRouteDecision]:
        """仅返回被选中优先使用新版的查询裁决（保持输入顺序）。"""
        selected: List[GrayRouteDecision] = []
        for item in queries:
            if isinstance(item, str):
                key, bucket = item, None
            else:
                key = str(item.get("query_id") or item.get("query_key") or item.get("query") or "")
                raw_bucket = item.get("gray_bucket")
                bucket = int(raw_bucket) if raw_bucket is not None else None
            decision = self.decide(key, gray_pct, mode, bucket)
            if decision.use_new_version:
                selected.append(decision)
        return selected


# 简短别名，便于以领域词汇 ``GrayRouter`` 引用。
GrayRouter = QueryGrayRouter
