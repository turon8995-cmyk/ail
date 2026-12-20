import numpy as np
@staticmethod
def array(data, dtype=None):
    return np.array(data, dtype=dtype)
@staticmethod
def zeros(shape, dtype=float):
    return np.zeros(shape, dtype=dtype)
@staticmethod
def ones(shape, dtype=float):
    return np.ones(shape, dtype=dtype)
@staticmethod
def full(shape, fill_value, dtype=None):
    return np.full(shape, fill_value, dtype=dtype)
@staticmethod
def empty(shape, dtype=float):
    return np.empty(shape, dtype=dtype)
@staticmethod
def eye(n, m=None, k=0, dtype=float):
    return np.eye(n, m, k, dtype=dtype)
@staticmethod
def arange(start, end=None, step=1, dtype=None):
    return np.arange(start, end, step, dtype=dtype)
@staticmethod
def linspace(start, end, num=50, endpoint=True):
    return np.linspace(start, end, num, endpoint=endpoint)
@staticmethod
def logspace(start, end, num=50, base=10.0):
    return np.logspace(start, end, num, base=base)
@staticmethod
def rand_uniform(start, end, size=None, seed=None):
    rng = np.random.default_rng(seed)
    return rng.uniform(start, end, size)
@staticmethod
def rand_int(start, end, size=None, seed=None):
    rng = np.random.default_rng(seed)
    return rng.integers(start, end, size)
@staticmethod
def randn(mean=0.0, std=1.0, size=None, seed=None):
    rng = np.random.default_rng(seed)
    return rng.normal(mean, std, size)
@staticmethod
def rand_choice(a, size=None, replace=True, p=None, seed=None):
    rng = np.random.default_rng(seed)
    return rng.choice(a, size=size, replace=replace, p=p)
@staticmethod
def shuffle(a, seed=None):
    rng = np.random.default_rng(seed)
    rng.shuffle(a)
@staticmethod
def permutation(a, seed=None):
    rng = np.random.default_rng(seed)
    return rng.permutation(a)
@staticmethod
def reshape(a, shape):
    return np.reshape(a, shape)
@staticmethod
def ravel(a):
    return np.ravel(a)
@staticmethod
def flatten(a):
    return np.asarray(a).flatten()
@staticmethod
def transpose(a, axes=None):
    return np.transpose(a, axes)
@staticmethod
def squeeze(a, axis=None):
    return np.squeeze(a, axis)
@staticmethod
def expand_dims(a, axis):
    return np.expand_dims(a, axis)
@staticmethod
def astype(a, dtype):
    return np.asarray(a).astype(dtype)
@staticmethod
def copy(a):
    return np.copy(a)
@staticmethod
def shape(a):
    return np.shape(a)
@staticmethod
def dtype(a):
    return np.asarray(a).dtype
@staticmethod
def ndim(a):
    return np.ndim(a)
@staticmethod
def size(a):
    return np.size(a)
@staticmethod
def add(a, b): return np.add(a, b)
@staticmethod
def subtract(a, b): return np.subtract(a, b)
@staticmethod
def multiply(a, b): return np.multiply(a, b)
@staticmethod
def divide(a, b): return np.divide(a, b)
@staticmethod
def power(a, p): return np.power(a, p)
@staticmethod
def sqrt(a): return np.sqrt(a)
@staticmethod
def exp(a): return np.exp(a)
@staticmethod
def log(a): return np.log(a)
@staticmethod
def log10(a): return np.log10(a)
@staticmethod
def log2(a): return np.log2(a)
@staticmethod
def sin(a): return np.sin(a)
@staticmethod
def cos(a): return np.cos(a)
@staticmethod
def tan(a): return np.tan(a)
@staticmethod
def abs(a): return np.abs(a)
@staticmethod
def round(a, decimals=0): return np.round(a, decimals)
@staticmethod
def floor(a): return np.floor(a)
@staticmethod
def ceil(a): return np.ceil(a)
@staticmethod
def clip(a, a_min, a_max): return np.clip(a, a_min, a_max)
@staticmethod
def sign(a): return np.sign(a)
@staticmethod
def safe_divide(a, b, fill=0.0):
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    out = np.full(np.broadcast(a, b).shape, fill, dtype=float)
    mask = b != 0
    out[mask] = a[mask] / b[mask]
    return out
@staticmethod
def sum(a, axis=None, keepdims=False):
    return np.sum(a, axis=axis, keepdims=keepdims)
@staticmethod
def mean(a, axis=None, keepdims=False):
    return np.mean(a, axis=axis, keepdims=keepdims)
@staticmethod
def std(a, axis=None, keepdims=False):
    return np.std(a, axis=axis, keepdims=keepdims)
@staticmethod
def var(a, axis=None, keepdims=False):
    return np.var(a, axis=axis, keepdims=keepdims)
@staticmethod
def min(a, axis=None): return np.min(a, axis=axis)
@staticmethod
def max(a, axis=None): return np.max(a, axis=axis)
@staticmethod
def argmin(a, axis=None): return np.argmin(a, axis=axis)
@staticmethod
def argmax(a, axis=None): return np.argmax(a, axis=axis)
@staticmethod
def cumsum(a, axis=None): return np.cumsum(a, axis=axis)
@staticmethod
def cumprod(a, axis=None): return np.cumprod(a, axis=axis)
@staticmethod
def median(a, axis=None): return np.median(a, axis=axis)
@staticmethod
def percentile(a, q, axis=None): return np.percentile(a, q, axis=axis)
@staticmethod
def unique(a, return_counts=False):
    return np.unique(a, return_counts=return_counts)
@staticmethod
def sort(a, axis=-1): return np.sort(a, axis=axis)
@staticmethod
def argsort(a, axis=-1): return np.argsort(a, axis=axis)
@staticmethod
def bincount(a): return np.bincount(a)
@staticmethod
def dot(a, b): return np.dot(a, b)
@staticmethod
def matmul(a, b): return np.matmul(a, b)
@staticmethod
def inv(a): return np.linalg.inv(a)
@staticmethod
def det(a): return np.linalg.det(a)
@staticmethod
def eig(a): return np.linalg.eig(a)
@staticmethod
def svd(a, full_matrices=True):
    return np.linalg.svd(a, full_matrices=full_matrices)
@staticmethod
def norm(a, ord=None, axis=None):
    return np.linalg.norm(a, ord=ord, axis=axis)
@staticmethod
def solve(A, b): return np.linalg.solve(A, b)
@staticmethod
def lstsq(A, b): return np.linalg.lstsq(A, b, rcond=None)
@staticmethod
def where(cond, x=None, y=None):
    if x is None and y is None:
        return np.where(cond)
    return np.where(cond, x, y)
@staticmethod
def any(a, axis=None): return np.any(a, axis=axis)
@staticmethod
def all(a, axis=None): return np.all(a, axis=axis)
@staticmethod
def isnan(a): return np.isnan(a)
@staticmethod
def isinf(a): return np.isinf(a)
@staticmethod
def logical_and(a, b): return np.logical_and(a, b)
@staticmethod
def logical_or(a, b): return np.logical_or(a, b)
@staticmethod
def argwhere(a): return np.argwhere(a)
@staticmethod
def select(condlist, choicelist, default=0):
    return np.select(condlist, choicelist, default=default)
@staticmethod
def top_k_indices(a, k, largest=True):
    idx = np.argsort(a)
    if largest:
        idx = idx[::-1]
    return idx[:k]
@staticmethod
def concatenate(arrays, axis=0):
    return np.concatenate(arrays, axis=axis)
@staticmethod
def vstack(arrays): return np.vstack(arrays)
@staticmethod
def hstack(arrays): return np.hstack(arrays)
@staticmethod
def stack(arrays, axis=0): return np.stack(arrays, axis=axis)
@staticmethod
def split(a, indices_or_sections, axis=0):
    return np.split(a, indices_or_sections, axis=axis)
@staticmethod
def array_split(a, indices_or_sections, axis=0):
    return np.array_split(a, indices_or_sections, axis=axis)
@staticmethod
def tile(a, reps): return np.tile(a, reps)
@staticmethod
def repeat(a, repeats, axis=None):
    return np.repeat(a, repeats, axis=axis)
@staticmethod
def meshgrid(*xi): return np.meshgrid(*xi)
@staticmethod
def normalize(a, eps=1e-8):
    a = np.asarray(a, dtype=float)
    return (a - a.min()) / (a.max() - a.min() + eps)
@staticmethod
def standardize(a, eps=1e-8):
    a = np.asarray(a, dtype=float)
    return (a - a.mean()) / (a.std() + eps)
@staticmethod
def softmax(a, axis=-1):
    a = np.asarray(a, dtype=float)
    e = np.exp(a - a.max(axis=axis, keepdims=True))
    return e / e.sum(axis=axis, keepdims=True)
@staticmethod
def one_hot(labels, num_classes=None):
    labels = np.asarray(labels, dtype=int)
    n = num_classes or labels.max() + 1
    out = np.zeros((labels.size, n), dtype=int)
    out[np.arange(labels.size), labels] = 1
    return out
@staticmethod
def cosine_sim(a, b):
    a, b = np.asarray(a), np.asarray(b)
    return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8)
@staticmethod
def euclidean(a, b):
    return np.linalg.norm(np.asarray(a) - np.asarray(b))
@staticmethod
def pairwise_dist(X, metric="euclidean"):
    X = np.asarray(X, dtype=float)
    if metric == "euclidean":
        diff = X[:, None, :] - X[None, :, :]
        return np.sqrt((diff ** 2).sum(-1))
    elif metric == "cosine":
        norm = X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-8)
        return 1 - norm @ norm.T
    raise ValueError(f"Unknown metric: {metric}")
@staticmethod
def info(a):
    a = np.asarray(a)
    return {
        "shape": a.shape, "dtype": a.dtype, "size": a.size,
        "ndim": a.ndim, "nbytes": a.nbytes,
        "min": a.min() if a.size else None,
        "max": a.max() if a.size else None,
        "mean": a.mean() if a.size else None,
    }
@staticmethod
def sliding_window(a, window, step=1):
    a = np.asarray(a)
    idx = np.arange(0, len(a) - window + 1, step)
    return np.stack([a[i:i + window] for i in idx])
@staticmethod
def moving_average(a, window):
    a = np.asarray(a, dtype=float)
    kernel = np.ones(window) / window
    return np.convolve(a, kernel, mode="valid")
@staticmethod
def batch_iter(X, y=None, batch_size=32, shuffle=True, seed=None):
    X = np.asarray(X)
    n = len(X)
    rng = np.random.default_rng(seed)
    idx = rng.permutation(n) if shuffle else np.arange(n)
    for i in range(0, n, batch_size):
        j = idx[i:i + batch_size]
        yield X[j] if y is None else (X[j], np.asarray(y)[j])
class NPUtils:

    # ---------- 数组信息 ----------
    @staticmethod
    def info(a):
        a = np.asarray(a)
        return {
            "shape": a.shape,
            "dtype": a.dtype,
            "size": a.size,
            "ndim": a.ndim,
            "nbytes": a.nbytes,
            "min": a.min() if a.size else None,
            "max": a.max() if a.size else None,
            "mean": a.mean() if a.size else None,
        }

    @staticmethod
    def normalize(a, eps=1e-8):

        a = np.asarray(a, dtype=float)
        return (a - a.min()) / (a.max() - a.min() + eps)

    @staticmethod
    def standardize(a, eps=1e-8):

        a = np.asarray(a, dtype=float)
        return (a - a.mean()) / (a.std() + eps)

    @staticmethod
    def softmax(a, axis=-1):

        a = np.asarray(a, dtype=float)
        e = np.exp(a - a.max(axis=axis, keepdims=True))
        return e / e.sum(axis=axis, keepdims=True)
    
    @staticmethod
    def cosine_sim(a, b):

        a, b = np.asarray(a), np.asarray(b)
        return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8)

    @staticmethod
    def euclidean(a, b):

        return np.linalg.norm(np.asarray(a) - np.asarray(b))

    @staticmethod
    def pairwise_dist(X, metric="euclidean"):

        X = np.asarray(X, dtype=float)
        if metric == "euclidean":
            diff = X[:, None, :] - X[None, :, :]
            return np.sqrt((diff ** 2).sum(-1))
        elif metric == "cosine":
            norm = X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-8)
            return 1 - norm @ norm.T
        raise ValueError(f"Unknown metric: {metric}")

    @staticmethod
    def one_hot(labels, num_classes=None):

        labels = np.asarray(labels, dtype=int)
        n = num_classes or labels.max() + 1
        out = np.zeros((labels.size, n), dtype=int)
        out[np.arange(labels.size), labels] = 1
        return out

    @staticmethod
    def sliding_window(a, window, step=1):

        a = np.asarray(a)
        idx = np.arange(0, len(a) - window + 1, step)
        return np.stack([a[i:i + window] for i in idx])

    @staticmethod
    def moving_average(a, window):

        a = np.asarray(a, dtype=float)
        kernel = np.ones(window) / window
        return np.convolve(a, kernel, mode="valid")

    @staticmethod
    def batch_iter(X, y=None, batch_size=32, shuffle=True):

        X = np.asarray(X)
        n = len(X)
        idx = np.random.permutation(n) if shuffle else np.arange(n)
        for i in range(0, n, batch_size):
            j = idx[i:i + batch_size]
            if y is None:
                yield X[j]
            else:
                yield X[j], np.asarray(y)[j]

    @staticmethod
    def safe_divide(a, b, fill=0.0):

        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        out = np.full_like(a, fill, dtype=float)
        mask = b != 0
        out[mask] = a[mask] / b[mask]
        return out

    @staticmethod
    def top_k_indices(a, k, largest=True):

        a = np.asarray(a)
        idx = np.argsort(a)
        if largest:
            idx = idx[::-1]
        return idx[:k]

    @staticmethod
    def mask_to_indices(mask):

        return np.argwhere(mask)
