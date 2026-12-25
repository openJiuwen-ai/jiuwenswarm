# Python code quality

Apply these rules to Python files in `tools/`, `rails/` and `skills/<name>/scripts/`.

## Language and style

- Use Python 3.11 or later and follow the project's naming and indentation conventions.
- Add type annotations and docstrings to new public functions.
- Avoid unnecessary comments.

## Imports

Use every module or class you import. Remove unused imports (Ruff F401). Do not import dependencies for hypothetical future features.

## File encoding

Specify UTF-8 explicitly for text files, including on Windows. A platform default such as GBK can cause Chinese text to be decoded incorrectly.

```python
path.write_text(content, encoding="utf-8")
content = path.read_text(encoding="utf-8")
with open(path, encoding="utf-8") as source:
    content = source.read()
```

## Check generated files

Run these checks on each new or modified Python file. Resolve syntax, lint and formatting errors before delivery.

```bash
python -c "import ast; ast.parse(open(r'<file>', encoding='utf-8').read())"
ruff check <file>
ruff format --check <file>
```
