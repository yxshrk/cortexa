"""A map of a repository: what each file defines, imports and uses.

Built by parsing (tree-sitter), not by asking a model, so it is repeatable and
fast enough to rebuild for every fix: five to ten seconds for Django's 3,000
files. A map built from the commit being edited can't be out of date.

Covers Python, TypeScript and JavaScript. Links are followed through imports,
aliases and re-exports. What parsing can't see is reported as "possible" or not
at all: calls on objects of unknown type, names built from strings, and HTTP
calls between a frontend and a backend.
"""
from __future__ import annotations

import ast
import json
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property

import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

_PY = Language(tree_sitter_python.language())
_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())
LANGUAGES = {
    ".py": _PY, ".pyi": _PY, ".ts": _TS, ".mts": _TS, ".cts": _TS, ".tsx": _TSX,
    ".js": _TSX, ".jsx": _TSX, ".mjs": _TSX, ".cjs": _TSX,
}
JS_RESOLVE = (".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# Bigger files are almost always generated, and would dominate the build.
MAX_PARSED_FILE = 400_000
MAX_PARSED_TOTAL = 60_000_000
MAX_SEARCH = 200  # files looked through for one re-exported name
MAX_BASE_BYTES = 200
MAX_CONFIG = 100_000

_DOTTED = re.compile(r"[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*\Z")


@dataclass(frozen=True)
class Definition:
    name: str  # "Class.method" for methods
    kind: str
    line: int
    end_line: int


@dataclass(frozen=True)
class Import:
    """``from module import name as alias``. ``name`` is None for the module
    itself and "*" for everything. ``local`` is False for ``export … from``."""

    module: str
    name: str | None
    alias: str
    line: int
    local: bool = True


@dataclass
class FileFacts:
    definitions: list[Definition] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    exports: dict[str, str] = field(default_factory=dict)  # public name -> local name
    # name -> [(line, what it was read from: None bare, "a.b" dotted, "" unknown)]
    refs: dict[str, list[tuple[int, str | None]]] = field(default_factory=lambda: defaultdict(list))
    # Names this file gives another meaning somewhere: parameters, variables, and
    # "module.name" where it sets an attribute on a module.
    rebound: set[str] = field(default_factory=set)
    dynamic: bool = False  # exports can't be listed by reading (module.exports, __getattr__)
    error_line: int | None = None


def _suffix(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def is_supported(path: str) -> bool:
    return _suffix(path) in LANGUAGES


def analyze(path: str, source: str) -> FileFacts:
    data = source.encode()
    root = Parser(LANGUAGES[_suffix(path)]).parse(data).root_node
    facts = FileFacts()
    if root.has_error:
        facts.error_line = _first_error(root)
    (_read_python if LANGUAGES[_suffix(path)] is _PY else _read_js)(root, facts)
    return facts


def _first_error(root: Node) -> int:
    node = root
    while True:
        child = next((c for c in node.children if c.has_error or c.is_missing), None)
        if child is None or child.is_error or child.is_missing:
            return (child or node).start_point[0] + 1
        node = child


def syntax_error(path: str, source: str) -> str | None:
    """Why this file can't be parsed, or None if it can (or isn't checked)."""
    suffix = _suffix(path)
    if suffix == ".json":
        try:
            json.loads(source)
        except ValueError as e:
            return str(e)
        except RecursionError:
            return "nested too deeply"
    if suffix not in LANGUAGES or len(source) > MAX_PARSED_FILE:
        return None
    root = Parser(LANGUAGES[suffix]).parse(source.encode()).root_node
    if not root.has_error:
        return None
    if LANGUAGES[suffix] is _PY:
        try:  # Python itself has the last word on syntax newer than the grammar
            ast.parse(source)
            return None
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            pass
    return f"syntax error near line {_first_error(root)}"


def _text(node: Node | None) -> str:
    return node.text.decode(errors="replace") if node is not None and node.text else ""


def _line(node: Node) -> int:
    return node.start_point[0] + 1


def _define(
    facts: FileFacts, node: Node, name: str, kind: str, owner: str | None, parent: Node | None = None
) -> None:
    outer = parent if parent and parent.type in ("decorated_definition", "export_statement") else node
    full = f"{owner}.{name}" if owner else name
    facts.definitions.append(Definition(full, kind, _line(outer), outer.end_point[0] + 1))


def _base_of(node: Node | None) -> str:
    # Reading every prefix of one long chain (a.b.c…) would take quadratic memory.
    if node is None or node.end_byte - node.start_byte > MAX_BASE_BYTES:
        return ""
    text = _text(node)
    return text if _DOTTED.match(text) else ""


def _rebind_attributes(left: Node | None, facts: FileFacts) -> None:
    """``settings.DEBUG = True`` makes the name, so it isn't a use of one."""
    for node in (left, *left.children) if left is not None else ():
        if node.type in ("attribute", "member_expression"):
            facts.rebound.add(_base_of(node))


# ─── Python ───────────────────────────────────────────────────────────────────
_PY_BINDERS = frozenset((
    "parameters", "lambda_parameters", "typed_parameter", "default_parameter", "typed_default_parameter",
    "list_splat_pattern", "dictionary_splat_pattern", "pattern_list", "tuple_pattern", "list_pattern",
    "for_statement", "for_in_clause", "as_pattern_target", "named_expression", "global_statement",
    "case_pattern", "dotted_name",  # dotted_name: a capture in a case pattern; imports aren't walked
))


def _read_python(root: Node, facts: FileFacts) -> None:
    # (node, its parent, enclosing class, is module level). The parent is carried
    # along because Node.parent searches from the root every time.
    stack: list[tuple[Node, Node | None, str | None, bool]] = [(root, None, None, True)]
    while stack:
        node, parent, owner, top = stack.pop()
        kind = node.type
        if kind in ("function_definition", "class_definition"):
            name = _text(node.child_by_field_name("name"))
            is_class = kind == "class_definition"
            facts.rebound.add(name)
            if top or owner:
                _define(facts, node, name, "class" if is_class else "function", owner, parent)
            if top:
                facts.exports[name] = name
                facts.dynamic |= name == "__getattr__"
            inner = name if is_class and top else None
            for child in node.children:
                if child != node.child_by_field_name("name"):
                    stack.append((child, node, inner if child.type == "block" else None, False))
            continue
        if kind == "import_statement":
            for item in node.children_by_field_name("name"):
                module = _text(item.child_by_field_name("name") if item.type == "aliased_import" else item)
                alias = _text(item.child_by_field_name("alias")) or module
                facts.imports.append(Import(module, None, alias, _line(node)))
                if top:
                    facts.exports[alias.split(".")[0]] = alias
            continue
        if kind == "import_from_statement":
            module = _text(node.child_by_field_name("module_name")).replace(" ", "")
            if any(c.type == "wildcard_import" for c in node.children):
                facts.imports.append(Import(module, "*", "*", _line(node)))
            for item in node.children_by_field_name("name"):
                name = _text(item.child_by_field_name("name") if item.type == "aliased_import" else item)
                alias = _text(item.child_by_field_name("alias")) or name
                facts.imports.append(Import(module, name, alias, _line(item)))
                if top:
                    facts.exports[alias] = alias
            continue
        if kind == "assignment":
            _rebind_attributes(node.child_by_field_name("left"), facts)
        if top and kind in ("assignment", "for_statement", "type_alias_statement"):
            left = node.child_by_field_name("left")
            for target in _identifiers(left) if left else ():
                facts.exports[target] = target
                if kind == "assignment" and left.type == "identifier":
                    _define(facts, node, target, "variable", None)
        # Names that can reach the module from elsewhere. Listing one too many
        # only means a broken import of it goes unreported.
        if kind in ("global_statement", "named_expression") or (
            top and kind in ("as_pattern_target", "case_pattern")
        ):
            for target in _identifiers(node):
                facts.exports.setdefault(target, target)
        if kind == "identifier":
            _python_ref(node, parent, facts)
        # if/try/with blocks at module level still define module names.
        in_class_body = owner if kind in ("block", "decorated_definition") else None
        still_top = top and kind not in ("lambda", "call", "list_comprehension", "generator_expression")
        for child in node.children:
            stack.append((child, node, in_class_body if kind != "module" else None, still_top))


def _python_ref(node: Node, parent: Node | None, facts: FileFacts) -> None:
    base: str | None = None
    if parent is not None:
        if parent.type == "keyword_argument" and parent.child_by_field_name("name") == node:
            return
        if parent.type == "attribute" and parent.child_by_field_name("attribute") == node:
            base = _base_of(parent.child_by_field_name("object"))
        elif parent.type in _PY_BINDERS or (
            parent.type == "assignment" and parent.child_by_field_name("left") == node
        ):
            facts.rebound.add(_text(node))
    name = _text(node)
    # globals()["X"] = … and sys.modules[__name__] = … add names we can't see.
    facts.dynamic |= (name == "globals" and base is None) or (name == "modules" and base == "sys")
    facts.refs[name].append((_line(node), base))


def _identifiers(node: Node) -> Iterator[str]:
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type in ("identifier", "shorthand_property_identifier_pattern"):
            yield _text(n)
        elif n.type not in ("attribute", "subscript", "member_expression", "subscript_expression"):
            stack.extend(n.children)


# ─── TypeScript and JavaScript ────────────────────────────────────────────────
_JS_DEFINITIONS = {
    "function_declaration": "function", "generator_function_declaration": "function",
    "function_signature": "function", "class_declaration": "class",
    "abstract_class_declaration": "class", "interface_declaration": "interface",
    "type_alias_declaration": "type", "enum_declaration": "enum", "internal_module": "namespace",
}
_JS_BINDERS = frozenset((
    "formal_parameters", "required_parameter", "optional_parameter", "rest_pattern", "array_pattern",
    "object_pattern", "pair_pattern", "assignment_pattern", "object_assignment_pattern",
    "for_in_statement", "catch_clause", "variable_declarator",
))
_JS_FUNCTION_VALUES = ("arrow_function", "function_expression", "class")
_JS_TRANSPARENT = ("program", "export_statement", "ambient_declaration", "lexical_declaration",
                   "variable_declaration", "expression_statement")


def _string(node: Node | None) -> str:
    return "".join(_text(c) for c in node.children if c.type == "string_fragment") if node else ""


def _read_js(root: Node, facts: FileFacts) -> None:
    stack: list[tuple[Node, Node | None, str | None, bool]] = [(root, None, None, True)]
    while stack:
        node, parent, owner, top = stack.pop()
        kind = node.type
        if kind == "import_statement":
            _js_import(node, facts)
            continue
        if kind == "export_statement" and _js_export(node, facts):
            continue
        name_node = node.child_by_field_name("name")
        inner = None
        if kind in _JS_DEFINITIONS:
            facts.rebound.add(_text(name_node))
        elif kind == "variable_declarator" and "require(" not in _text(node.child_by_field_name("value"))[:8]:
            facts.rebound.update(_identifiers(name_node) if name_node else ())
        elif kind == "assignment_expression":
            _rebind_attributes(node.child_by_field_name("left"), facts)
        elif kind == "arrow_function":
            facts.rebound.add(_text(node.child_by_field_name("parameter")))
        elif kind == "shorthand_property_identifier_pattern":
            facts.rebound.add(_text(node))
        if kind in _JS_DEFINITIONS and name_node:
            if top:
                _define(facts, node, _text(name_node), _JS_DEFINITIONS[kind], None, parent)
                inner = _text(name_node)
        elif kind == "variable_declarator" and name_node and top:
            value = node.child_by_field_name("value")
            if name_node.type == "identifier":
                is_function = value is not None and value.type in _JS_FUNCTION_VALUES
                _define(facts, node, _text(name_node), "function" if is_function else "variable", None)
            if value is not None and value.type == "call_expression":
                _js_require(value, name_node, facts)
        elif kind == "method_definition" and owner and name_node:
            _define(facts, node, _text(name_node), "method", owner)
        elif kind == "call_expression":
            target = node.child_by_field_name("function")
            if target is not None and target.type == "import":
                args = node.child_by_field_name("arguments")
                module = _string(next((c for c in args.children if c.type == "string"), None)) if args else ""
                if module:
                    facts.imports.append(Import(module, None, "", _line(node)))
        elif kind == "member_expression":
            base = _base_of(node.child_by_field_name("object"))
            facts.dynamic |= base == "exports" or (
                base == "module" and _text(node.child_by_field_name("property")) == "exports"
            )
        elif kind in ("identifier", "type_identifier", "property_identifier", "shorthand_property_identifier"):
            _js_ref(node, parent, facts)
        for child in node.children:
            if child == name_node and kind in (*_JS_DEFINITIONS, "variable_declarator", "method_definition"):
                continue
            in_class = inner or (owner if kind == "class_body" else None)
            stack.append((child, node, in_class, top and kind in _JS_TRANSPARENT))


def _js_ref(node: Node, parent: Node | None, facts: FileFacts) -> None:
    base: str | None = None
    if node.type == "property_identifier":
        # Object keys and class fields aren't uses of anything.
        if parent is None or parent.type != "member_expression":
            return
        base = _base_of(parent.child_by_field_name("object"))
    elif parent is not None and parent.type == "nested_type_identifier" and parent.child_by_field_name("name") == node:
        base = _base_of(parent.child_by_field_name("module"))
    elif parent is not None and parent.type in _JS_BINDERS:
        facts.rebound.add(_text(node))
    facts.refs[_text(node)].append((_line(node), base))


def _js_import(node: Node, facts: FileFacts) -> None:
    module = _string(node.child_by_field_name("source"))
    clause = next((c for c in node.children if c.type == "import_clause"), None)
    if not module:
        return
    if clause is None:  # import "./styles"
        facts.imports.append(Import(module, None, "", _line(node)))
        return
    for part in clause.children:
        if part.type == "identifier":
            facts.imports.append(Import(module, "default", _text(part), _line(part)))
        elif part.type == "namespace_import":
            alias = next((_text(c) for c in part.children if c.type == "identifier"), "")
            facts.imports.append(Import(module, None, alias, _line(part)))
        elif part.type == "named_imports":
            for spec in part.children:
                if spec.type == "import_specifier":
                    name = _text(spec.child_by_field_name("name"))
                    alias = _text(spec.child_by_field_name("alias")) or name
                    facts.imports.append(Import(module, name, alias, _line(spec)))


def _js_require(call: Node, target: Node, facts: FileFacts) -> None:
    if _text(call.child_by_field_name("function")) != "require":
        return
    args = call.child_by_field_name("arguments")
    module = _string(next((c for c in args.children if c.type == "string"), None)) if args else ""
    if module and target.type == "identifier":
        facts.imports.append(Import(module, None, _text(target), _line(call)))
    elif module:
        for name in _identifiers(target):
            facts.imports.append(Import(module, name, name, _line(call)))


def _js_export(node: Node, facts: FileFacts) -> bool:
    """Record what is exported. True if nothing inside needs walking."""
    module = _string(node.child_by_field_name("source"))
    clause = next((c for c in node.children if c.type == "export_clause"), None)
    tokens = {c.type for c in node.children}
    if clause is not None:
        for spec in clause.children:
            if spec.type != "export_specifier":
                continue
            name = _text(spec.child_by_field_name("name"))
            alias = _text(spec.child_by_field_name("alias")) or name
            if module:
                facts.imports.append(Import(module, name, alias, _line(spec), local=False))
            facts.exports[alias] = name
            if not module:
                facts.refs[name].append((_line(spec), None))
        return True
    if module:  # export * from, export * as ns from
        ns = next((c for c in node.children if c.type == "namespace_export"), None)
        alias = next((_text(c) for c in ns.children if c.type == "identifier"), "") if ns else "*"
        facts.imports.append(Import(module, None if ns else "*", alias, _line(node), local=False))
        if ns:
            facts.exports[alias] = alias
        return True
    if "=" in tokens:  # export = thing
        facts.dynamic = True
    declaration = node.child_by_field_name("declaration")
    if "default" in tokens:
        named = declaration.child_by_field_name("name") if declaration else node.child_by_field_name("value")
        local = _text(named) if named is not None and named.type in ("identifier", "type_identifier") else ""
        facts.exports["default"] = local or "default"
        if not local:
            facts.definitions.append(Definition("default", "default export", _line(node), node.end_point[0] + 1))
    elif declaration is not None:
        if name := _text(declaration.child_by_field_name("name")):
            facts.exports[name] = name
        parts = list(declaration.children)
        for d in declaration.children:  # export declare const ...
            if d.type in ("lexical_declaration", "variable_declaration"):
                parts += d.children
        for d in parts:
            if d.type == "variable_declarator":
                for target in _identifiers(d.child_by_field_name("name")):
                    facts.exports[target] = target
            elif d.type in _JS_DEFINITIONS:  # export declare function ...
                name = _text(d.child_by_field_name("name"))
                facts.exports[name] = name
    return False


# ─── the whole repository ─────────────────────────────────────────────────────
@dataclass(frozen=True)
class Binding:
    """What a local name stands for: a symbol, or a whole file if name is None."""

    path: str
    name: str | None


@dataclass(frozen=True)
class Broken:
    importer: str
    line: int
    name: str
    target: str


class CodeGraph:
    """``cache`` maps path to (source, facts), so a rebuild after an edit only
    parses the files that changed."""

    def __init__(self, files: Mapping[str, str], cache: dict[str, tuple[str, FileFacts]] | None = None):
        cache = {} if cache is None else cache
        self._files = files
        self.facts: dict[str, FileFacts] = {}
        self.skipped = 0
        total = 0
        for path in sorted(files):
            if not is_supported(path):
                continue
            source = files[path]
            total += len(source)
            if len(source) > MAX_PARSED_FILE or total > MAX_PARSED_TOTAL:
                self.skipped += 1
                continue
            hit = cache.get(path)
            if hit is None or hit[0] != source:
                hit = cache[path] = (source, analyze(path, source))
            self.facts[path] = hit[1]
        self._bindings: dict[str, dict[str, Binding]] = {}
        self._resolved: dict[tuple[str, str], str | None] = {}
        self._origins: dict[tuple[str, str], Binding | None] = {}
        self._offered: dict[tuple[str, str], bool] = {}

    # ── resolving imports ──
    def resolve(self, importer: str, module: str) -> str | None:
        """The file an import refers to, or None if it isn't in this repository."""
        if not module:
            return None
        python = LANGUAGES[_suffix(importer)] is _PY
        key = (posixpath.dirname(importer), ("py:" if python else "js:") + module)
        if key not in self._resolved:
            find = self._resolve_python if python else self._resolve_js
            self._resolved[key] = find(key[0], module)
        return self._resolved[key]

    def _resolve_python(self, folder: str, module: str) -> str | None:
        dots = len(module) - len(module.lstrip("."))
        tail = module[dots:].replace(".", "/")
        if dots:
            for _ in range(dots - 1):
                folder = posixpath.dirname(folder)
            return self._python_file(posixpath.join(folder, tail) if tail else folder)
        # Absolute: the source root is one of the folders above the importer. A
        # folder that is itself a package isn't one, or `import copy` inside
        # utils/ would find utils/copy.py.
        while True:
            for root in (folder, posixpath.join(folder, "src")):
                if posixpath.join(root, "__init__.py") in self._files:
                    continue
                if found := self._python_file(posixpath.join(root, tail)):
                    return found
            if not folder:
                return None
            folder = posixpath.dirname(folder)

    def _python_file(self, base: str) -> str | None:
        return next((p for p in (f"{base}.py", f"{base}/__init__.py", f"{base}.pyi", f"{base}/__init__.pyi")
                     if p.lstrip("/") in self._files), None)

    def _resolve_js(self, folder: str, module: str) -> str | None:
        if module.startswith("."):
            return self._js_file(posixpath.normpath(posixpath.join(folder, module)))
        for pattern, targets in self._aliases_for(folder):
            head, star, tail = pattern.partition("*")
            if not (module.startswith(head) and module.endswith(tail) and (star or module == pattern)):
                continue
            middle = module[len(head) : len(module) - len(tail)] if star else ""
            for target in targets:
                if found := self._js_file(posixpath.normpath(target.replace("*", middle))):
                    return found
        return None

    def _js_file(self, base: str) -> str | None:
        stem, ext = posixpath.splitext(base)
        options = [base, *(base + s for s in JS_RESOLVE), *(f"{base}/index{s}" for s in JS_RESOLVE)]
        if ext in (".js", ".jsx", ".mjs", ".cjs"):  # TypeScript imports name the built file
            options += [stem + s for s in JS_RESOLVE]
        return next((p for p in options if p in self._files), None)

    def _aliases_for(self, folder: str) -> list[tuple[str, list[str]]]:
        while True:
            for name in ("tsconfig.json", "jsconfig.json"):
                if (path := posixpath.join(folder, name)) in self._aliases:
                    return self._aliases[path]
            if not folder:
                return []
            folder = posixpath.dirname(folder)

    @cached_property
    def _aliases(self) -> dict[str, list[tuple[str, list[str]]]]:
        out = {}
        for path, source in self._files.items():
            if posixpath.basename(path) not in ("tsconfig.json", "jsconfig.json") or len(source) > MAX_CONFIG:
                continue
            options = _loose_json(source).get("compilerOptions")
            options = options if isinstance(options, dict) else {}
            root = posixpath.join(posixpath.dirname(path), str(options.get("baseUrl") or "."))
            paths = options.get("paths") if isinstance(options.get("paths"), dict) else {}
            out[path] = [
                (pattern, [posixpath.join(root, str(t)) for t in targets])
                for pattern, targets in paths.items() if isinstance(targets, list)
            ]
            if options.get("baseUrl"):
                out[path].append(("*", [posixpath.join(root, "*")]))
        return out

    # ── following names ──
    def bindings(self, path: str) -> dict[str, Binding]:
        """Local name -> what it was imported from, for imports inside the repo."""
        if path not in self._bindings:
            found: dict[str, Binding] = {}
            for imp in self.facts[path].imports:
                if imp.name == "*" or not imp.alias:
                    continue
                if bound := self._target(path, imp):
                    found[imp.alias] = bound
            self._bindings[path] = found
        return self._bindings[path]

    def _target(self, importer: str, imp: Import) -> Binding | None:
        path = self.resolve(importer, imp.module)
        if path == importer:  # services/stripe.py importing the stripe package
            return None
        if imp.name is None:
            return Binding(path, None) if path else None
        if _suffix(importer) in (".py", ".pyi"):
            submodule = self.resolve(importer, f"{imp.module.rstrip('.') and imp.module + '.'}{imp.name}"
                                     if imp.module.strip(".") else imp.module + imp.name)
            own = self.facts.get(path) if path else None
            if submodule and submodule != path and not (own and imp.name in own.exports):
                return Binding(submodule, None)
        return Binding(path, imp.name) if path else None

    def origin(self, path: str, name: str) -> Binding | None:
        """Where a name offered by a file is really defined."""
        key = (path, name)
        if key not in self._origins:
            self._origins[key] = self._find_origin(path, name, set())
        return self._origins[key]

    def _find_origin(self, path: str, name: str, seen: set[tuple[str, str]]) -> Binding | None:
        # ``seen`` is shared by the whole search: modules may re-export each other.
        facts = self.facts.get(path)
        if facts is None or (path, name) in seen or len(seen) > MAX_SEARCH:
            return None
        seen.add((path, name))
        local = facts.exports.get(name)
        if local is not None:
            bound = self.bindings(path).get(local) or self.bindings(path).get(name)
            if bound is None or bound == Binding(path, name):
                return Binding(path, local)
            return bound if bound.name is None else self._find_origin(bound.path, bound.name, seen)
        for imp in facts.imports:
            if imp.name == "*" and (star := self.resolve(path, imp.module)):
                if found := self._find_origin(star, name, seen):
                    return found
        return None

    def _offers(self, path: str, name: str) -> bool:
        """Whether a file has this name. Unknown counts as yes: only what is
        certain gets reported."""
        key = (path, name)
        if key not in self._offered:
            self._offered[key] = self._search_offer(path, name)
        return self._offered[key]

    def _search_offer(self, path: str, name: str) -> bool:
        queue, seen = [path], {path}
        while queue:
            facts = self.facts.get(current := queue.pop())
            if facts is None or facts.dynamic or facts.error_line or name in facts.exports:
                return True
            for imp in facts.imports:
                if imp.name != "*":
                    continue
                star = self.resolve(current, imp.module)
                if star is None or len(seen) > MAX_SEARCH:
                    return True
                if star not in seen:
                    seen.add(star)
                    queue.append(star)
        return False

    def broken_references(self) -> set[Broken]:
        """Names used from a file in this repository that doesn't have them:
        ``from access import gone`` and ``access.gone()``."""
        out = set()
        for path, facts in self.facts.items():
            for imp in facts.imports:
                if imp.name in (None, "*"):
                    continue
                bound = self._target(path, imp)
                if bound and bound.name and not self._offers(bound.path, bound.name):
                    out.add(Broken(path, imp.line, bound.name, bound.path))
            # A name that also means something else in this file isn't followed:
            # in `def f(config): config.x`, config isn't the module.
            modules = {
                alias: bound.path
                for alias, bound in self.bindings(path).items()
                if bound.name is None and alias not in facts.rebound
            }
            for name, uses in facts.refs.items():
                if name.startswith("__"):  # __file__, __name__: every module has them
                    continue
                for line, base in uses:
                    target = modules.get(base) if base else None
                    if target and f"{base}.{name}" not in facts.rebound and not self._offers(target, name) and not self._submodule(target, name):
                        out.add(Broken(path, line, name, target))
        return out

    def _submodule(self, path: str, name: str) -> bool:
        """``package.name`` may be a file in the package, not a name in it."""
        folder, file = posixpath.split(path)
        return file.startswith("__init__.") and any(
            p.startswith(posixpath.join(folder, name) + end) for p in self._files for end in (".", "/")
        )

    # ── questions ──
    @cached_property
    def _imported_by(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for path, facts in self.facts.items():
            for imp in facts.imports:
                bound = self._target(path, imp) if imp.name != "*" else None
                target = bound.path if bound else self.resolve(path, imp.module)
                if target and target != path:
                    out[target].add(path)
        return out

    def importers(self, path: str) -> list[str]:
        return sorted(self._imported_by.get(path, ()))

    def imported(self, path: str) -> list[str]:
        facts = self.facts.get(path)
        found = {self.resolve(path, i.module) for i in facts.imports} if facts else set()
        found |= {b.path for b in self.bindings(path).values()} if facts else set()
        return sorted(p for p in found if p and p != path)

    def enclosing(self, path: str, line: int) -> str | None:
        inside = [d for d in self.facts[path].definitions if d.line <= line <= d.end_line and d.kind != "variable"]
        return min(inside, key=lambda d: d.end_line - d.line).name if inside else None

    def usages(self, path: str, name: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
        """(certain, possible) uses of a definition, as (file, line)."""
        owner, _, short = name.rpartition(".")
        home = Binding(path, owner or name)
        certain: set[tuple[str, int]] = set()
        possible: set[tuple[str, int]] = set()
        for other, facts in self.facts.items():
            bound = self.bindings(other)
            # Every local name that stands for the definition (or its class).
            aliases = {a for a, b in bound.items() if b.name and self.origin(b.path, b.name) == home}
            modules = {a for a, b in bound.items() if b.name is None and self.origin(b.path, home.name) == home}
            if other == path:
                aliases.add(home.name)
            if owner:
                direct = aliases | {f"{m}.{owner}" for m in modules}
                if other == path:
                    direct |= {"self", "cls", "this", "super()"}
            else:
                direct = modules
                for alias in aliases:
                    certain |= {(other, n) for n, base in facts.refs.get(alias, ()) if base is None}
                certain |= {
                    (other, i.line) for i in facts.imports
                    if i.name and i.name != "*" and (t := self._target(other, i)) and t.name
                    and self.origin(t.path, t.name) == home
                }
            for line, base in facts.refs.get(short, ()):
                if base is None:
                    continue
                if base in direct:
                    certain.add((other, line))
                elif not self._is_something_else(bound.get(base)):
                    possible.add((other, line))
        # Assigning a variable defines it; it isn't a use.
        certain -= {(path, d.line) for d in self.facts[path].definitions if d.name == name and d.kind == "variable"}
        return sorted(certain), sorted(possible - certain)

    def _is_something_else(self, base: Binding | None) -> bool:
        """Whether an object is known not to have the member being looked for:
        another module or class. A shared instance (``client.query()``) could."""
        if base is None:
            return False
        home = base if base.name is None else self.origin(base.path, base.name)
        if home is None:
            return False
        facts = self.facts.get(home.path)
        return home.name is None or any(
            d.name == home.name and d.kind == "class" for d in (facts.definitions if facts else ())
        )


def _loose_json(source: str) -> dict:
    """tsconfig files may have comments and trailing commas."""
    for text in (source, _strip_json_extras(source)):
        try:
            value = json.loads(text)
            return value if isinstance(value, dict) else {}
        except (ValueError, RecursionError):
            continue
    return {}


def _strip_json_extras(source: str) -> str:
    """Without comments and trailing commas. A scanner, because a regex can take
    quadratic time on a malformed file."""
    out: list[str] = []
    i = 0
    while i < len(source):
        char = source[i]
        if char == '"':
            end = i + 1
            while end < len(source) and source[end] != '"':
                end += 2 if source[end] == "\\" else 1
            out.append(source[i : end + 1])
            i = end + 1
        elif source.startswith(("//", "/*"), i):
            end = source.find("\n" if source[i + 1] == "/" else "*/", i + 2)
            if end == -1:
                break
            i = end if source[end] == "\n" else end + 2
        else:
            if char in "}]" and out and out[-1] == ",":
                out.pop()
            if not char.isspace():  # outside strings, spaces mean nothing
                out.append(char)
            i += 1
    return "".join(out)
