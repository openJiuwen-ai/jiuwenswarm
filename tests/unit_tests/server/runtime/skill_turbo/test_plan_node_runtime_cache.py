"""批次缓存只经节点运行时绑定，独立节点树之间不共享。"""

from jiuwenswarm.server.runtime.skill_turbo.plan_node import PlanNode


class Node(PlanNode):
    async def _execute(self, inputs):
        return inputs


def test_cache_binding_reaches_nested_nodes_and_can_be_removed():
    leaf = Node('leaf', '')
    child = Node('child', '', [leaf])
    root = Node('root', '', [child])
    assert root.batch_runtime_cache is None
    cache = {}
    root.set_runtime_callbacks(batch_runtime_cache=cache)
    leaf.batch_runtime_cache['initialized'] = True
    assert root.batch_runtime_cache is child.batch_runtime_cache is cache
    assert cache == {'initialized': True}
    other = Node('other', '')
    assert other.batch_runtime_cache is None
    root.set_runtime_callbacks()
    assert all(node.batch_runtime_cache is None for node in (root, child, leaf))
    assert cache == {'initialized': True}
