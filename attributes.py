# 关键字
KEYWORDS = {"&", "return", "def", "len", "while", "if", "for", "break", "@",
            "print", "input", "mode", "int", "float", "string", "train",
            "layer_auto", "layer", "import", "as", "list", "bool", "signal",
            "with", "get", "new", "run", "id", "case", "callback", "exit",
            "main", "try", "and", "or", "not", "dict"}

# 训练相关标记
TRAIN_KEY = {"train_finish", "layer_auto"}

# 类型字
TYPE_KEY = {"int", "float", "train", "string", "list", "dictionary", "bool", "dict"}

# 语句开头
STMT_STARTERS = {"return", "def", "while", "if", "for", "break",
                 "print", "input", "int", "float", "string", "train", "mode",
                 "layer_auto", "import", "list", "bool", "signal", "case", "dict"}

# 符号开头
KEY_SYMBOL = {"&", "@"}

# 全局状态
FUNCTION_dictionary = {}
TYPE_dictionary = {"int": {}, "float": {}, "string": {}, "train": {}, "list": {}, "bool": {}, "dict": {}}
CLASS_dictionary = {}
CALL_STACK = []
last_return = {}
last_value = None
DECORATOR_STATE = {"pending": None}
IMPORT_STATE = {"files": [], "current": None, "root": None}
INSTANCE_STORE = {}
TRUE_WORDS = {"true", "True"}
FALSE_WORDS = {"false", "False"}
LIST_dictionary = {}
DIC_dictionary = {}
# 内置函数
import builtins

BUILTIN_FUNCTIONS = {}
for _name in ("abs", "bool", "chr", "dict", "float", "hash", "hex",
              "int", "len", "list", "max", "min", "oct", "ord", "print",
              "repr", "round", "set", "sorted", "str", "sum", "tuple", "type"):
    BUILTIN_FUNCTIONS[_name] = getattr(builtins, _name)

# 正则
pattern = r'"[^"]*"|\d+\.?\d*|[A-Za-z_]\w*|[+\-*/()=:.{}<>@&,\[\]!]'

