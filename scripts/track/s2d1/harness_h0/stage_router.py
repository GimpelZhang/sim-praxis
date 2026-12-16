"""H0 stage router: bare VLA closed loop pass-through (S2B1 同构).

每控制步恰好查询一次冻结 VLA 并原样返回已适配 env action；不分解阶段、
不做守卫/恢复/反馈/记忆。作为进化父代 H_0。"""
from __future__ import annotations


class Controller:
    def __init__(self, params: dict):
        self.params = dict(params)

    def act(self, obs, query):
        return query()
