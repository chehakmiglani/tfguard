"""Just enough HCL parsing to find a block and change one attribute in place.

Everything outside the edited span, comments included, stays byte for byte the same.
"""
import re
from dataclasses import dataclass, field

_IDENT = re.compile(r"[A-Za-z_][\w-]*")
_HEREDOC = re.compile(r"<<-?([A-Za-z_]\w*)[ \t]*\r?\n")


def mask(text):
    """Same-length copy with comments blanked and string contents replaced by 'x'."""
    out = list(text)
    i, n = 0, len(text)
    stack = []  # 's' inside a string, a number is the brace depth inside ${ }

    def blank(a, b, ch):
        for k in range(a, b):
            out[k] = ch

    while i < n:
        if stack and stack[-1] == "s":
            if text[i] == "\\":
                blank(i, min(i + 2, n), "x")
                i += 2
            elif text[i:i + 3] in ("$${", "%%{"):
                blank(i, i + 3, "x")
                i += 3
            elif text[i:i + 2] in ("${", "%{"):
                blank(i, i + 2, "x")
                stack.append(0)
                i += 2
            else:
                if text[i] == '"':
                    stack.pop()
                    if stack:
                        out[i] = "x"
                else:
                    out[i] = "x"
                i += 1
            continue
        inside = bool(stack)
        c = text[i]
        if c == '"':
            stack.append("s")
        elif inside and c == "{":
            stack[-1] += 1
        elif inside and c == "}":
            if stack[-1] == 0:
                stack.pop()
            else:
                stack[-1] -= 1
        elif not inside and (c == "#" or text.startswith("//", i)):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j, " ")
            i = j
            continue
        elif not inside and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j, " ")
            i = j
            continue
        elif not inside and (m := _HEREDOC.match(text, i)):
            close = re.compile(rf"^[ \t]*{m.group(1)}[ \t]*$", re.M).search(text, m.end())
            j = close.end() if close else n
            blank(i, j, "x")
            i = j
            continue
        if inside:
            out[i] = "x"
        i += 1
    return "".join(out)


@dataclass
class Attr:
    name: str
    start: int
    value_start: int
    value_end: int


@dataclass
class Block:
    type: str
    labels: list
    start: int
    body_start: int
    body_end: int
    end: int
    items: list = field(default_factory=list)

    def attr(self, name):
        return next((a for a in self.items if isinstance(a, Attr) and a.name == name), None)

    def blocks(self, type_):
        return [b for b in self.items if isinstance(b, Block) and b.type == type_]


def _match(m, i):
    depth = 0
    for j in range(i, len(m)):
        if m[j] in "{[(":
            depth += 1
        elif m[j] in "}])":
            depth -= 1
            if depth == 0:
                return j
    raise ValueError("unbalanced brackets")


def _string_end(m, i):
    return m.index('"', i + 1) + 1


def parse(text, start=0, end=None, m=None):
    """Attributes and blocks directly inside text[start:end]."""
    m = mask(text) if m is None else m
    end = len(text) if end is None else end
    items, i = [], start
    while i < end:
        if m[i].isspace() or m[i] == ",":
            i += 1
            continue
        begin = i
        if m[i] == '"':
            j = _string_end(m, i)
            name = text[i + 1:j - 1]
        else:
            found = _IDENT.match(m, i)
            if not found:
                raise ValueError(f"unexpected {text[i]!r} at offset {i}")
            j, name = found.end(), found.group()
        labels = []
        while True:
            while j < end and m[j] in " \t":
                j += 1
            if j < end and m[j] == '"':
                k = _string_end(m, j)
                labels.append(text[j + 1:k - 1])
                j = k
            elif j < end and (word := _IDENT.match(m, j)):   # labels may be written without quotes
                labels.append(word.group())
                j = word.end()
            else:
                break
        if j < end and m[j] == "{":
            close = _match(m, j)
            items.append(Block(name, labels, begin, j + 1, close, close + 1,
                               parse(text, j + 1, close, m)))
            i = close + 1
        elif j < end and m[j] in "=:":
            v = j + 1
            while v < end and m[v] in " \t":
                v += 1
            k = v
            while k < end and m[k] not in "\n,":
                k = _match(m, k) + 1 if m[k] in "{[(" else k + 1
            stop = v + len(m[v:k].rstrip())
            items.append(Attr(name, begin, v, stop))
            i = k
        else:
            raise ValueError(f"cannot parse near {text[begin:begin + 40]!r}")
    return items


def literal(text, attr):
    """The string an attribute is set to, or None unless it is a plain literal."""
    raw = text[attr.value_start:attr.value_end]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        inner = raw[1:-1]
        if not re.search(r'(?<!\\)"|\$\{|%\{', inner):
            return inner
    return None


def _indent(text, pos):
    line = text.rfind("\n", 0, pos) + 1
    return re.match(r"[ \t]*", text[line:]).group()


def set_attr(text, block, name, expr):
    """Set an attribute of a block parsed from this exact text."""
    old = block.attr(name)
    if old:
        return text[:old.value_start] + expr + text[old.value_end:]
    pad = _indent(text, block.start)
    body = text[block.body_start:block.body_end]
    if "\n" not in body:  # one-line block: open it up
        inner = body.strip()
        lines = ([inner] if inner else []) + [f"{name} = {expr}"]
        new = "\n" + "".join(f"{pad}  {line}\n" for line in lines) + pad
        return text[:block.body_start] + new + text[block.body_end:]
    return text[:block.body_start] + f"\n{pad}  {name} = {expr}" + text[block.body_start:]


def remove_item(text, item):
    """Remove an attribute or block together with the lines it fills."""
    end = item.value_end if isinstance(item, Attr) else item.end
    line = text.rfind("\n", 0, item.start) + 1
    stop = text.find("\n", end)
    stop = len(text) if stop < 0 else stop + 1
    if text[line:item.start].strip() or mask(text)[end:stop].strip(" \t\r\n,"):
        return text[:item.start] + text[end:]
    if text[:line].endswith("\n\n") and text[stop:stop + 1] in ("\n", ""):
        line -= 1  # do not leave two blank lines behind
    return text[:line] + text[stop:]
