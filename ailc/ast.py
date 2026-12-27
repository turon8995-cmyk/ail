from dataclasses import dataclass, field


class Node:
    __slots__ = ()


@dataclass
class Num(Node):
    raw: str       
    value: float


@dataclass
class Str(Node):
    value: str


@dataclass
class Name(Node):
    name: str         


@dataclass
class ListLit(Node):
    items: list


@dataclass
class Paren(Node):
    expr: Node


@dataclass
class Unary(Node):
    op: str
    operand: Node


@dataclass
class BinOp(Node):
    op: str
    left: Node
    right: Node


@dataclass
class StrConcat(Node):
    parts: list


@dataclass
class Call(Node):
    name: str
    args: list


@dataclass
class Index(Node):
    obj: Node
    index: Node


@dataclass
class AmpRef(Node):
    base: str
    call_args: list = None     # list[Node] or None
    methods: list = None       # [(name, list[Node]|None), ...]


@dataclass
class Shorthand(Node):
    left: Node
    options: list


@dataclass
class Logical(Node):
    op: str
    left: Node
    right: Node


# ---------------- 语句 ----------------
@dataclass
class Program(Node):
    stmts: list
    package: str = None
    package_needs: list = None


@dataclass
class Mode(Node):
    name: str


@dataclass
class Decl(Node):
    kind: str         
    name: str
    value: Node


@dataclass
class Assign(Node):
    name: str
    value: Node


@dataclass
class MemberAssign(Node):
    obj: str
    member: str
    value: Node


@dataclass
class IndexAssign(Node):
    path: str
    index: Node
    value: Node


@dataclass
class ClassMember(Node):
    cls: str
    kind: str
    member: str
    value: Node


@dataclass
class Def(Node):
    name: str
    params: list
    body: list
    decorator: object = None
    owner: str = None
    python_name: str = None
    collection: str = None
    sema_key: str = None


@dataclass
class ClassDef(Node):
    cls: str
    func: Def


@dataclass
class If(Node):
    cond: Node
    then: list
    otherwise: list = None


@dataclass
class While(Node):
    cond: Node
    body: list


@dataclass
class For(Node):
    var: str
    start: Node
    end: Node
    body: list


@dataclass
class Break(Node):
    pass


@dataclass
class Return(Node):
    value: Node = None


@dataclass
class Print(Node):
    value: Node = None


@dataclass
class Input(Node):
    value: Node = None


@dataclass
class LenStmt(Node):
    value: Node


@dataclass
class ExprStmt(Node):
    expr: Node


@dataclass
class ExprSeq(Node):
    exprs: list


@dataclass
class Import(Node):
    rel: str
    namespace: str = None
    attribute: bool = False
    package: str = None


@dataclass
class PackageSet(Node):
    alias: str
    param: str
    value: str


@dataclass
class BlockAssign(Node):
    """类/实例块内无类型成员覆写：`screen 90x80` / `background red`。"""
    name: str
    value: str
    expr: object = None


@dataclass
class Marker(Node):
    kind: str
    name: str = None


@dataclass
class LayerBlock(Node):
    rows: list


@dataclass
class Save(Node):
    value: Node


@dataclass
class Decorator(Node):
    name: str
    double: bool = False
    kind: str = None


@dataclass
class AmpStmt(Node):
    base: str
    call_args: list = None       # list[Node] (or None when specs/new)
    methods: list = None         # [(name, list[Node]|None), ...]
    block: list = None           # list[stmt] or None
    collection: str = None
    specs: list = None           # parsed param-spec dicts when .new present
    params: list = None          # exit/try parameter names


@dataclass
class CollectionFunc(Node):
    collection: str
    func: Def


@dataclass
class CollectionMember(Node):
    collection: str
    kind: str
    member: str
    value: Node


@dataclass
class LayerDef(Node):
    name: str
    rows: list


@dataclass
class BoolDecl(Node):
    name: str
    expr: Node


@dataclass
class BoolToggle(Node):
    name: str


@dataclass
class SignalStmt(Node):
    name: str
    target: str
    args: list


@dataclass
class Case(Node):
    codes: list
    body: list
