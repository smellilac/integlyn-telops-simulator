"""Run with uv run --with jsonschema==4.25.1 scripts/stock_contracts.py after gh release download."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

root = Path(__file__).resolve().parents[1]
pin = json.loads((root / "contracts.lock.json").read_bytes())
assets = root / "artifacts/contracts"
bundle = (assets / f"{pin['name']}-{pin['version']}.tar").read_bytes()
manifest = (assets / "contracts-manifest.json").read_bytes()


def verify(condition):
    if not condition:
        raise ValueError("Invalid contract release or schema version")


verify(hashlib.sha256(bundle).hexdigest() == pin["sha256"])
verify(hashlib.sha256(manifest).hexdigest() == "0fd842f82e176aef3a5157fa0f047416c311f38f2831bd15f446b370c5b29a17")
verify(json.loads(manifest)["source"]["commit"] == "d42d36330d42fca8394cca753aa8c3ab988c343d")
with tarfile.open(fileobj=io.BytesIO(bundle)) as archive:
    prefix = f"{pin['name']}-{pin['version']}/"
    verify(archive.extractfile(prefix + "contracts-manifest.json").read() == manifest)
    schemas = [json.load(archive.extractfile(f)) for f in archive if f.name.endswith(".schema.json")]
registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in schemas)


def validate(name, doc):
    schema = next(s for s in schemas if s["$id"].endswith(":" + name))
    Draft202012Validator(schema, registry=registry, format_checker=FormatChecker()).validate(doc)


config = json.loads((root / "docs/analytical-source.json").read_bytes())
verify(config["schemaVersion"] == "1.1")
validate("integration-configuration", config)
with tempfile.TemporaryDirectory() as temp:
    path = Path(temp)
    for name in ("Stock.cs", "StockExchange.cs"):
        shutil.copyfile(root / "src" / name, path / name)
    shutil.copyfile(root / "global.json", path / "global.json")
    (path / "Exchange.csproj").write_text("""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><TargetFramework>net10.0</TargetFramework><OutputType>Exe</OutputType>
<ImplicitUsings>enable</ImplicitUsings><Nullable>enable</Nullable></PropertyGroup></Project>""")
    (path / "Program.cs").write_text("""
using System.Text.Json;
using System.Text.Json.Serialization;
using Simulator;
var options = new JsonSerializerOptions(JsonSerializerDefaults.Web) { DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull };
var source = new Stock(new(StockSystem.Gateway, "collector1"));
var snapshot = (Dictionary<string, object>)source.Read("warehouse","all","snapshot",new(),default).Body;
source.Apply(new(0,StockAction.Suspend,0));
source.Apply(new(1,StockAction.Withdraw,1));
var changes = source.Read("warehouse","all","changes",new((string)snapshot["throughCursor"]),default);
var batch = (StockBatch)source.Read("warehouse","all","export",new(),default).Body;
File.WriteAllText("documents.json", JsonSerializer.Serialize(new object[] { snapshot, changes.Body, batch.Manifest!, JsonDocument.Parse(batch.Payload) }, options));
""")
    subprocess.run(["dotnet", "run", "--project", "Exchange.csproj"], cwd=temp, check=True)
    for document in json.loads((path / "documents.json").read_bytes()):
        verify(document["kind"] == "FULL_PAYLOAD" or document["schemaVersion"] == "1.0")
        validate("inventory", document)
print("PASS release, analytical-source, snapshot, changes, manifest and payload")
