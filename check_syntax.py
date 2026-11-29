import ast, pathlib, sys

src = pathlib.Path(__file__).resolve().parent / "src"
files = list(src.rglob("*.py"))
errors = []
for f in files:
    try:
        ast.parse(f.read_text(encoding="utf-8"))
    except SyntaxError as e:
        errors.append((str(f), str(e)))

if errors:
    print("SYNTAX ERRORS:")
    for path, err in errors:
        print(f"  {path}: {err}")
    sys.exit(1)
else:
    print(f"All {len(files)} files parsed OK")
