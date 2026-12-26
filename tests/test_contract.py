"""What users rely on. A failure here is a changed promise, not a broken test:
run ``uv run python tests/test_contract.py`` only if you mean to change it."""

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import kopexa
from kopexa._generated import resources
from kopexa._generated.fields import ENUMS
from kopexa._resource import Resource

ROOT = Path(__file__).parent.parent
SNAPSHOT = Path(__file__).parent / "contract.json"
ONCE = {"create", "archive", "unarchive", "override_risk_rating", "clear_risk_rating_override"}


def public(value, path):
    found = {}
    for name, member in vars(value).items():
        if name.startswith("_") and name != "__init__":
            continue
        if isinstance(member, property):
            found[f"{path}.{name}"] = "property"
        elif isinstance(member, classmethod | staticmethod) or callable(member):
            function = getattr(member, "__func__", member)
            found[f"{path}.{name}"] = str(inspect.signature(function))
    return found


def contract():
    found = {}
    for name in sorted(kopexa.__all__):
        member = getattr(kopexa, name)
        if inspect.isclass(member):
            found[name] = " < ".join(c.__name__ for c in member.__mro__[1:-1])
            found |= public(member, name)
        elif callable(member):
            found[name] = str(inspect.signature(member))
    for name, member in sorted(vars(resources).items()):
        if inspect.isclass(member) and issubclass(member, Resource) and member is not Resource:
            found |= public(member, name)
    return dict(sorted(found.items()))


def test_the_public_api():
    assert contract() == json.loads(SNAPSHOT.read_text())


def calls_of(method):
    source = inspect.getsource(method)
    return [
        n for n in ("_create", "_act", "_update", "_delete", "_batch") if f"self.{n}(" in source
    ]


def test_what_only_its_key_makes_repeatable():
    for resource in vars(resources).values():
        if not (inspect.isclass(resource) and issubclass(resource, Resource)):
            continue
        for name, method in vars(resource).items():
            if not name.startswith("_"):
                once = bool({"_create", "_act"} & set(calls_of(method)))
                assert once == (name in ONCE), f"{resource.__name__}.{name}"


def test_apps_only():
    """The SDK signs in as an app. Personal API tokens have no place in it."""
    for path in [ROOT / "README.md", *(ROOT / "src").rglob("*.py")]:
        text = path.read_text("utf-8")
        assert "kpx" not in text, path
        assert not re.search(r"API\s+token", text), path


def test_the_readme_uses_real_values():
    known = {value for values in ENUMS.values() for value in values}
    used = set(re.findall(r'"([A-Z]+(?:_[A-Z]+)+)"', (ROOT / "README.md").read_text("utf-8")))
    assert used
    assert used - {"QUERY_STRING"} <= known


def test_what_was_generated_is_up_to_date():
    script = ROOT / "scripts" / "generate.py"
    done = subprocess.run([sys.executable, script, "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture
def generator():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import generate
    finally:
        sys.path.pop(0)
    return generate


def test_an_unknown_operation_stops_the_generator(generator):
    import yaml

    spec = yaml.safe_load(generator.SOURCE.read_text())
    spec["paths"]["/v1/new"] = {"get": {"operationId": "publishNews"}}
    with pytest.raises(generator.GeneratorError, match="publishNews"):
        generator.Generator(spec).files()
    del spec["paths"]["/v1/new"], spec["paths"]["/v1/spaces/{space}/vendors/{vendor}:archive"]
    with pytest.raises(generator.GeneratorError, match="no longer in the API"):
        generator.Generator(spec).files()


def test_a_write_without_a_key_stops_the_generator(generator):
    import yaml

    spec = yaml.safe_load(generator.SOURCE.read_text())
    create = spec["paths"]["/v1/spaces/{space}/assets"]["post"]
    create["parameters"] = [p for p in create["parameters"] if p["name"] != "Idempotency-Key"]
    with pytest.raises(generator.GeneratorError, match="createAsset"):
        generator.Generator(spec).files()


@pytest.mark.parametrize(
    ("operation", "method"),
    [
        ("listAssetKinds", ("asset_kinds", "list")),
        ("updateAssetKind", ("asset_kinds", "update")),
        ("batchUpsertKpiMeasurements", ("kpi_measurements", "batch_upsert")),
        ("getPolicy", ("policies", "get")),
        ("archiveVendor", ("vendors", "archive")),
        ("createAccessToken", None),
    ],
)
def test_usual_operations_name_themselves(generator, operation, method):
    assert generator.method_of(operation) == method


def test_the_import_stays_light():
    code = "import sys, kopexa; print('kopexa._generated.resources' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"


if __name__ == "__main__":
    SNAPSHOT.write_text(json.dumps(contract(), indent=1) + "\n")
