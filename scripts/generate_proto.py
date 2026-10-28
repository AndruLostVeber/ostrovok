"""Компиляция единственных межсервисных контрактов; результат не коммитится."""
from pathlib import Path
from grpc_tools import protoc

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "libs" / "common" / "generated"
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "__init__.py").touch()
proto = ROOT / "api" / "proto"
code = protoc.main(["protoc", f"-I{proto}", f"--python_out={OUT}", f"--grpc_python_out={OUT}",
                    *map(str, sorted(proto.glob("*.proto")))])
if code:
    raise SystemExit(code)
# protoc генерирует абсолютные импорты, а контракты — часть пакета common.
for path in OUT.glob("*_pb2_grpc.py"):
    source = path.read_text()
    import re
    path.write_text(re.sub(r"^import (\w+_pb2) as", r"from . import \1 as", source, flags=re.M))
