"""Build both launchers. Read only pinned third-party payloads from a local distribution."""
import argparse, ast, hashlib, json, os, shutil, subprocess, tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
SRC = HERE / "src"
CORE = SRC / "core"
NAME = "舞会助手.exe"
STAMP = "DANCE_PAYLOAD_SHA256_f52ca071b9ab4e1199783bd0f11c27c7_0123456789".encode("utf-16le")


def compile_stub(tmp, name, files, manifest=False):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    output = tmp / (name + ".exe")
    args = [str(compiler), "/nologo", "/target:winexe", "/optimize+", "/codepage:65001",
            "/win32icon:" + str(HERE / "assets/wujian.ico"),
            "/platform:anycpu", "/reference:System.Windows.Forms.dll",
            "/reference:System.IO.Compression.dll", "/reference:System.Drawing.dll",
            "/reference:System.Web.Extensions.dll", "/out:" + str(output)]
    if manifest:
        args.append("/win32manifest:" + str(SRC / "ui/app.manifest"))
    subprocess.run(args + list(map(str, files)), cwd=tmp, check=True)
    raw = output.read_bytes()
    if not 8192 <= len(raw) <= 2000000 or STAMP not in raw:
        raise ValueError((name, len(raw), raw.count(STAMP)))
    return raw


def sources(tmp):
    entries = {}
    allowed = set(json.loads((SRC / "files.json").read_text("utf8")))
    for path in sorted(CORE.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".js", ".css", ".yaml", ".md", ".txt"}:
            key = path.relative_to(CORE).as_posix()
            if key not in allowed:
                raise ValueError("Unlisted file " + key)
            value = path.read_text("utf-8-sig")
            if path.suffix == ".py":
                ast.parse(value, filename=key, feature_version=(3,11))
            entries[key] = value.encode("utf8")
    if set(entries) != allowed:
        raise ValueError("Missing source file")
    entries["library.json"] = b"[]"
    entries["recordings.json"] = b'{"members":{},"charts":{},"arrangements":[],"cutClocks":{},"clocks":{},"inserts":{}}'
    entries["播放器外壳.exe"] = compile_stub(tmp, "stage", [SRC/"player/Stage.cs"])
    return entries


def build(runtime, destination):
    pins = json.loads((SRC / "runtime.json").read_text("utf8"))
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        tmp = Path(work)
        stub = compile_stub(tmp, "assistant", sorted((SRC/"ui").glob("*.cs")), True)
        files = sources(tmp)
        candidate = tmp / NAME
        with ZipFile(runtime) as base, candidate.open("xb+") as stream:
            stream.write(stub)
            with ZipFile(stream,"w",compression=ZIP_DEFLATED,compresslevel=3) as out:
                out.writestr("dance-package",f"Dance-Single-v1\n{len(stub)}\nassistant\n")
                for key, data in files.items():
                    out.writestr(key,data)
                for key, expected in pins.items():
                    if not key.startswith(("离线听写/", "节拍模型/", "gpu_runtime/")) or key in files:
                        raise ValueError(key)
                    digest = hashlib.sha256()
                    with base.open(key) as reader, out.open(key,"w") as writer:
                        while chunk := reader.read(1048576):
                            digest.update(chunk)
                            writer.write(chunk)
                    if digest.hexdigest()!=expected:
                        raise ValueError("Runtime checksum mismatch: "+key)
            stream.flush()
            stream.seek(len(stub))
            stamp = hashlib.file_digest(stream,"sha256").hexdigest().encode("utf-16le")
            stream.seek(0)
            stream.write(stub.replace(STAMP,stamp))
        with ZipFile(candidate) as archive:
            if archive.testzip() or set(archive.namelist()) != set(pins)|set(files)|{"dance-package"}:
                raise ValueError("Invalid payload")
        candidate.rename(destination)
        print(destination)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime",type=Path,default=HERE/NAME)
    parser.add_argument("--out",type=Path,default=HERE/"build"/NAME)
    options=parser.parse_args()
    build(options.runtime.resolve(),options.out.resolve())
