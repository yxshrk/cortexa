# The code map

Before changing a function, you need to know who else uses it. Text search is a poor way to find out: searching for `charge` also finds `charge_count`, comments, and another file's own `charge`, and misses a call to `bill()` after `from billing import charge as bill`. The code map answers the question by reading the code's structure. No AI model is involved, so the same code always gives the same map.

Code: [`backend/services/code_graph.py`](../backend/services/code_graph.py). Claude uses it through [`workspace.py`](../backend/services/workspace.py).

## How it is built

```mermaid
flowchart LR
  A["1 · Download<br/>one commit, in memory"] --> B["2 · Parse<br/>each file on its own"]
  B --> C["3 · Link<br/>imports to files,<br/>names to definitions"]
  C --> D["4 · Answer<br/>outline · usages ·<br/>broken uses"]
```

**1. Download one commit.** The backend downloads the repository as it is at the tip of the default branch and keeps it in memory. Nothing is cloned to disk.

**2. Parse each file.** [Tree-sitter](https://tree-sitter.github.io/tree-sitter/) turns a file's text into a syntax tree, and one walk over the tree records four lists:

| List | Example from `backend/services/access.py` |
|---|---|
| **Definitions**: name, kind, lines | `require_project`, function, lines 18-24 |
| **Imports**: module, name, local name | `from dependencies import User` |
| **Exports**: names other files can import | `require_project`, `_is_member` |
| **References**: every name used, its line, and what it was read from | `access.require_project` is recorded as `require_project`, read from `access` |

**3. Link the files.** Two questions turn separate lists into a graph:

- *Which file is this import?* For Python, relative dots and the folders above the importing file are tried, the way Python finds modules. For TypeScript, relative paths, `index` files and the aliases in `tsconfig.json` (`@/lib/api`). An import that matches no file is a library, and is left out.
- *Where is this name really defined?* A file may only pass a name on (`export * from "./money"`, or an `__init__.py` that imports it). The map follows these hops until it reaches the definition.

**4. Answer questions.** Links are worked out when asked, from the lists above.

## What Claude sees

Two tools use the map. This is real output for this repository, shortened:

```text
outline(backend/services/access.py)
  Defines:      18-24 function require_project
                27-37 function _is_member
  Imports:      backend/dependencies.py, backend/services/supabase_writer.py, …
  Imported by:  backend/routers/actions.py, backend/routers/plan.py, … (9 files)

find_usages(backend/services/access.py, require_project)
  backend/routers/connect.py:48 in connect_start: project = access.require_project(sb, user, body.projectId)
  backend/routers/plan.py:110 in generate_plan: await asyncio.to_thread(access.require_project, sb, …)
  … 18 in total
```

`find_usages` gives two groups, **certain** and **possible**. If `ws` arrives as a function argument, parsing can't tell whether `ws.graph()` means `Workspace.graph`, so that call is listed as possible. Claude is told the difference instead of being given a guess as a fact.

The backend also uses the map to check Claude's work. It looks for uses of names that no longer exist, both `from services.access import require_project` and `access.require_project(…)`, before and after the edit, and sends back any that are new.

## Why it is rebuilt every time

A stored map has to be kept in step with the code, and a stale one is worse than none: it sends Claude to lines that have moved. Building from the commit being edited avoids the problem, and is quick next to the minutes a fix takes:

| Repository | Files mapped | Time |
|---|---|---|
| Cortexa | 92 files, 1,075 definitions, 249 file-to-file links | 0.1 s |
| Django | about 3,000 files | 5 to 10 s, depending on how busy the laptop was |

While Claude edits, only changed files are parsed again.

This is also why there is no graph database. The graph is small enough to hold in memory, is used by one job, and is thrown away afterwards.

## Choosing where to start

The map says how code is connected, not which file a task is about. [`code_locate.py`](../backend/services/code_locate.py) does that when a plan is made. It scores every file on the task's words, giving more weight to rarer words (BM25) and extra points for matches in the path or in the names of definitions. The top three become suggestions. On 60 past Django bug fixes the first suggestion was right 60% of the time, and one of the top three 87% of the time ([how it was measured](../backend/README.md#accuracy-tests)).

## Limits

- **Python, TypeScript and JavaScript only.** Claude can still search and edit other files.
- **The breakage check covers names in modules, not methods.** If Claude renames a method, `user.save()` elsewhere is not reported, because the map can't know what `user` is. `find_usages` lists it as a possible use. A module's name that the same file also uses for a variable or parameter isn't followed either.
- **It doesn't check arguments or types.** Adding a required parameter breaks callers without breaking an import.
- **It can't see** names built from strings, or HTTP calls from a frontend to a backend.
- Files over 400,000 characters are skipped, as they are almost always generated. The map stops at 60 million characters in total.
