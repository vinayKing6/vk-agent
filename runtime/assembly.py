"""P1.9：无副作用的依赖解析与多端口校验，不导入或构造扩展实例。

结构化错误参考 kitagent 的 EngineErrorDetail；图排序和原子组合规则来自
本项目设计 §3.3。这里不实现运行中重载、版本迁移或包自动发现。
"""

from dataclasses import dataclass, asdict
import heapq


@dataclass(frozen=True)
class AssemblyErrorDetail:
    code: str
    message: str
    extensions: tuple[str, ...] = ()
    ports: tuple[str, ...] = ()

    def as_dict(self):
        return asdict(self)


class AssemblyError(ValueError):
    """保持原 ValueError 兼容性，同时允许调用方按稳定 code 处理错误。"""

    def __init__(self, code, message, *, extensions=(), ports=()):
        self.detail = AssemblyErrorDetail(code, message, tuple(extensions), tuple(ports))
        super().__init__(message)


def component_id(factory):
    return getattr(factory, "id", "runtime.context")


def declared_ports(factory):
    return set(getattr(factory, "provides", ())) | set(getattr(factory, "replaces", ()))


def resolve_order(extension_types, base_bindings):
    """稳定拓扑排序：requires/after 的目标先执行，before 的目标后执行。

    声明均引用组件 id。缺少目标立即报错，因此互相引用的扩展需 use(A, B)
    一次提交。普通提供者先于该端口的替换者；多个替换者按显式顺序或 id 排序。
    """
    factories = tuple(dict.fromkeys((*extension_types, *base_bindings.values())))
    nodes = {}
    for factory in factories:
        owner = component_id(factory)
        if not isinstance(owner, str) or not owner.strip():
            raise AssemblyError("invalid_metadata", "Component requires a non-empty id")
        if owner in nodes:
            raise AssemblyError("duplicate_id", f"Duplicate component owner: {owner}", extensions=(owner,))
        nodes[owner] = factory
        version = getattr(factory, "version", "")
        if not isinstance(version, str) or not version.strip():
            raise AssemblyError("invalid_metadata", f"{owner}: version must be non-empty", extensions=(owner,))
        if not isinstance(getattr(factory, "splittable", False), bool):
            raise AssemblyError("invalid_metadata", f"{owner}: splittable must be bool", extensions=(owner,))
        for field in ("requires", "before", "after", "conflicts"):
            names = getattr(factory, field, ())
            if (not isinstance(names, tuple) or any(not isinstance(name, str) or not name for name in names)
                    or len(set(names)) != len(names)):
                raise AssemblyError("invalid_metadata", f"{owner}: {field} must contain unique ids", extensions=(owner,))

    edges = {owner: set() for owner in nodes}

    def link(first, second):
        if first not in nodes or second not in nodes:
            raise AssemblyError("missing_dependency", f"Missing dependency/order target: {first} -> {second}", extensions=(first, second))
        edges[first].add(second)

    for owner, factory in nodes.items():
        for dependency in (*getattr(factory, "requires", ()), *getattr(factory, "after", ())):
            link(dependency, owner)
        for target in getattr(factory, "before", ()):
            link(owner, target)

    # 替换意图本身形成提供者到替换者的顺序；不靠导入/挂载先后猜测优先级。
    ports = set(base_bindings)
    for factory in extension_types:
        ports.update(declared_ports(factory))
    for port in sorted(ports):
        providers = [factory for factory in extension_types
                     if port in declared_ports(factory) and port not in factory.replaces]
        if len(providers) > 1:
            owners = tuple(sorted(component_id(factory) for factory in providers))
            raise AssemblyError("provider_conflict", f"{port} has multiple providers; declare replaces explicitly: {owners}", extensions=owners, ports=(port,))
        predecessor = providers[0] if providers else base_bindings.get(port)
        for factory in extension_types:
            if port in factory.replaces and predecessor is not None and predecessor is not factory:
                link(component_id(predecessor), component_id(factory))

    indegree = {owner: 0 for owner in nodes}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1
    ready = [owner for owner, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        owner = heapq.heappop(ready)
        ordered.append(nodes[owner])
        for target in sorted(edges[owner]):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)
    if len(ordered) != len(nodes):
        blocked = tuple(sorted(owner for owner, degree in indegree.items() if degree))
        raise AssemblyError("dependency_cycle", f"Dependency cycle or blocked by cycle: {blocked}", extensions=blocked)
    return tuple(ordered)


def active_factories(ordered, extension_types, bindings):
    """原子多端口包只能全部生效或全部被替换；拆分必须显式选择 splittable。"""
    dormant = set()
    for factory in extension_types:
        declared = declared_ports(factory)
        active = {port for port in declared if bindings.get(port) is factory}
        if len(declared) > 1 and not getattr(factory, "splittable", False):
            if active and active != declared:
                raise AssemblyError(
                    "partial_replacement", f"{factory.id}: partial replacement of atomic ports; declare splittable=True or replace all ports",
                    extensions=(factory.id,), ports=tuple(sorted(declared)),
                )
            if not active:
                dormant.add(factory)
    required = set(bindings.values()) | (set(extension_types) - dormant)
    active = tuple(factory for factory in ordered if factory in required)
    ids = {component_id(factory) for factory in active}
    for factory in active:
        for dependency in getattr(factory, "requires", ()):
            if dependency not in ids:
                raise AssemblyError("inactive_dependency", f"{component_id(factory)} requires inactive component {dependency}", extensions=(component_id(factory), dependency))
        for conflict in getattr(factory, "conflicts", ()):
            if conflict in ids:
                raise AssemblyError("declared_conflict", f"{component_id(factory)} conflicts with {conflict}", extensions=(component_id(factory), conflict))
    return active


def explain(base_bindings, ordered_extensions):
    """纯数据报告，可打印或保存；不泄露活动实例，调用方修改副本不会改绑定。"""
    report = {
        port: {"provider": component_id(factory), "version": factory.version,
               "reason": "fallback" if component_id(factory) == "runtime.context" else "default",
               "history": (component_id(factory),)}
        for port, factory in base_bindings.items()
    }
    for factory in ordered_extensions:
        for port in sorted(declared_ports(factory)):
            previous = report.get(port)
            report[port] = {
                "provider": factory.id, "version": factory.version,
                "reason": (f"replaces {previous['provider']}" if port in factory.replaces
                           else f"provides over {previous['provider']}") if previous else "provides",
                "history": (*previous["history"], factory.id) if previous else (factory.id,),
            }
    return {port: report[port] for port in sorted(report)}
