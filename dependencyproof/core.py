"""Review explicitly supplied manifest, source and package metadata only."""

import ast
import json
import re
import sys
import tomllib
from collections import defaultdict
from typing import Any
from packaging.requirements import Requirement, InvalidRequirement
from packaging.utils import canonicalize_name
from packaging.version import Version, InvalidVersion

MAX_BYTES = 256 * 1024
MAX_ITEMS = 300
MAX_FINDINGS = 300
JS_PACKAGE = re.compile(r"^(?:@[a-zA-Z0-9._~-]+/)?[a-zA-Z0-9._~-]+$")
PY_NAME = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?$")
JS_EXACT = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
JS_IMPORT = re.compile(
    r"""^\s*(?:import\s+(?:[^'";]+?\s+from\s+)?|export\s+[^'";]+?\s+from\s+)(?P<q>['"])(?P<module>[^'"]+)(?P=q)\s*;?\s*$"""
)
JS_REQUIRE = re.compile(
    r"""^\s*(?:const|let|var)\s+[\w$]+\s*=\s*require\(\s*(?P<q>['"])(?P<module>[^'"]+)(?P=q)\s*\)\s*;?\s*$"""
)
NODE_BUILTINS = frozenset(
    "assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http http2 https module net os path perf_hooks process punycode querystring readline repl stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)


class InputError(ValueError):
    pass


def bounded(text: str, name: str) -> str:
    if not isinstance(text, str) or len(text) > MAX_BYTES:
        raise InputError(f"{name} must be UTF-8 text within {MAX_BYTES} bytes")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError as exc:
        raise InputError(f"{name} is not valid UTF-8") from exc
    if size > MAX_BYTES or text.count("\n") > 10000:
        raise InputError(f"{name} exceeds supported bounds")
    return text


def limited_list(value, name):
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise InputError(f"{name} must be a list with at most {MAX_ITEMS} entries")
    return value


def strict_json(text):
    def object_hook(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise InputError("Duplicate JSON object key")
            result[k] = v
        return result

    try:
        return json.loads(
            bounded(text, "JSON"),
            object_pairs_hook=object_hook,
            parse_constant=lambda _: (_ for _ in ()).throw(
                InputError("Nonfinite JSON number")
            ),
        )
    except InputError:
        raise
    except (ValueError, RecursionError) as e:
        raise InputError("Invalid JSON manifest") from e


def normalize(name, ecosystem):
    if not isinstance(name, str) or len(name) > 214:
        raise InputError("Invalid package name")
    if ecosystem == "python" and PY_NAME.fullmatch(name):
        return canonicalize_name(name)
    if ecosystem == "npm" and JS_PACKAGE.fullmatch(name):
        return name
    raise InputError(f"Invalid {ecosystem} package name")


def observation(
    code, status, message, action, *, name=None, location=None, detail=None
):
    return {
        "code": code,
        "status": status,
        "name": name,
        "location": location,
        "message": message,
        "action": action,
        "detail": detail,
    }


def parse_npm(text):
    raw = strict_json(text)
    if not isinstance(raw, dict):
        raise InputError("package.json must be an object")
    declarations = []
    for section in (
        "dependencies",
        "devDependencies",
        "peerDependencies",
        "optionalDependencies",
    ):
        table = raw.get(section, {})
        if not isinstance(table, dict):
            raise InputError(f"{section} must be an object")
        for name, constraint in table.items():
            name = normalize(name, "npm")
            if not isinstance(constraint, str) or not 1 <= len(constraint) <= 500:
                raise InputError(f"Invalid dependency spec for {name}")
            declarations.append(
                dict(
                    name=name,
                    constraint=constraint,
                    section=section,
                    location=f"package.json:{section}.{name}",
                    conditional=False,
                    extras=[],
                )
            )
    if len(declarations) > MAX_ITEMS:
        raise InputError("Too many dependencies")
    scripts = raw.get("scripts", {})
    if not isinstance(scripts, dict) or any(
        not isinstance(v, str) for v in scripts.values()
    ):
        raise InputError("scripts must map names to strings")
    return declarations, raw, []


def _requirement(spec, section, location):
    try:
        req = Requirement(spec)
    except InvalidRequirement:
        return None, observation(
            "UNSUPPORTED_REQUIREMENT",
            "unknown",
            "Requirement could not be interpreted as PEP 508.",
            "Supply a standard PEP 508 requirement or confirm the installer-specific syntax.",
            location=location,
        )
    # Never follow direct URLs or evaluate markers; they are metadata only.
    return (
        dict(
            name=normalize(req.name, "python"),
            constraint=str(req.specifier),
            section=section,
            location=location,
            conditional=bool(req.marker),
            extras=sorted(req.extras),
            direct_reference=bool(req.url),
        ),
        None,
    )


def parse_requirements(text):
    declarations = []
    findings = []
    for line_no, line in enumerate(bounded(text, "requirements").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.split(r"\s+#", line, maxsplit=1)[0]
        # Do not follow includes, credentials, URLs or installer flags.
        if line.startswith("-") or line.endswith("\\") or " --" in line:
            findings.append(
                observation(
                    "INSTALLER_DIRECTIVE",
                    "unknown",
                    "Installer-specific directive is not followed.",
                    "Supply resolved requirement text without flags, includes or continuations.",
                    location=f"requirements:{line_no}",
                )
            )
            continue
        item, issue = _requirement(line, "requirements", f"requirements:{line_no}")
        if item:
            declarations.append(item)
        else:
            findings.append(issue)
    if len(declarations) > MAX_ITEMS or len(findings) > MAX_ITEMS:
        raise InputError("Too many requirement records")
    return declarations, {}, findings


def parse_pyproject(text):
    try:
        raw = tomllib.loads(bounded(text, "pyproject"))
    except (tomllib.TOMLDecodeError, RecursionError) as e:
        raise InputError("Invalid pyproject TOML") from e
    project = raw.get("project", {})
    if not isinstance(project, dict):
        raise InputError("[project] must be a table")
    sections = [("project.dependencies", project.get("dependencies", []))]
    optional = project.get("optional-dependencies", {})
    if not isinstance(optional, dict):
        raise InputError("optional-dependencies must be a table")
    sections += [(f"project.optional-dependencies.{k}", v) for k, v in optional.items()]
    declarations = []
    findings = []
    for section, items in sections:
        if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
            raise InputError(f"{section} must contain requirement strings")
        for index, spec in enumerate(items, 1):
            item, issue = _requirement(spec, section, f"pyproject:{section}[{index}]")
            if item:
                declarations.append(item)
            else:
                findings.append(issue)
    dynamic = project.get("dynamic", [])
    tools = raw.get("tool", {})
    if not isinstance(dynamic, list) or not isinstance(tools, dict):
        raise InputError("Invalid project.dynamic or tool table")
    if (
        "dependencies" in dynamic
        or "optional-dependencies" in dynamic
        or "poetry" in tools
        or "dependency-groups" in raw
    ):
        findings.append(
            observation(
                "UNRESOLVED_PYPROJECT",
                "unknown",
                "Additional or dynamic dependency declarations may exist.",
                "Supply resolved PEP 508 dependency text for those declarations separately.",
            )
        )
    if len(declarations) > MAX_ITEMS or len(findings) > MAX_ITEMS:
        raise InputError("Too many project requirements")
    return declarations, raw, findings


def package_from_spec(spec):
    if spec.startswith(("./", "../", "/", "#", "file:")):
        return None, "local"
    if spec.startswith("node:"):
        part = spec[5:].split("/")[0]
        return (
            (None, "builtin")
            if part in NODE_BUILTINS or spec in ("node:test", "node:sqlite")
            else (None, "unknown")
        )
    if ":" in spec:
        return None, "unknown"
    parts = spec.split("/")
    if parts[0] in NODE_BUILTINS:
        return None, "builtin"
    name = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
    if not JS_PACKAGE.fullmatch(name):
        return None, "unknown"
    return name, "package"


def parse_imports(source, ecosystem):
    source = bounded(source, "imports")
    result = []
    findings = []
    if ecosystem == "python":
        try:
            tree = ast.parse(source)
        except (SyntaxError, RecursionError) as e:
            return [], [
                observation(
                    "IMPORT_SOURCE_SYNTAX",
                    "unknown",
                    "Supplied Python text could not be parsed.",
                    "Supply valid complete source or syntactically complete import statements.",
                    location=f"imports:{getattr(e,'lineno',None) or '?'}",
                )
            ]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                result.extend(
                    (alias.name.split(".")[0], "absolute", node.lineno)
                    for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    result.append((node.module or ".", "local", node.lineno))
                elif node.module:
                    result.append((node.module.split(".")[0], "absolute", node.lineno))
    else:
        for number, line in enumerate(source.splitlines(), 1):
            if not line.strip() or line.strip().startswith("//"):
                continue
            match = JS_IMPORT.fullmatch(line) or JS_REQUIRE.fullmatch(line)
            if not match:
                findings.append(
                    observation(
                        "UNPARSED_IMPORT_STATEMENT",
                        "unknown",
                        "Statement is outside the supported static import syntax.",
                        "Supply a standalone ES import/export-from or simple require assignment.",
                        location=f"imports:{number}",
                    )
                )
                continue
            spec = match.group("module")
            name, kind = package_from_spec(spec)
            result.append((name or spec, kind, number))
    if len(result) > MAX_ITEMS or len(findings) > MAX_ITEMS:
        raise InputError("Too many import records")
    return sorted(result, key=lambda item: item[2]), findings


def parse_metadata(rows, ecosystem):
    result = {}
    for row in limited_list(rows, "metadata"):
        if not isinstance(row, dict) or set(row) - {
            "name",
            "versions",
            "import_names",
            "provenance",
        }:
            raise InputError("Invalid metadata record")
        name = normalize(row.get("name"), ecosystem)
        if name in result:
            raise InputError("Repeated metadata package")
        versions = limited_list(row.get("versions", []), "versions")
        imports = limited_list(row.get("import_names", []), "import_names")
        if any(not isinstance(v, str) or not 1 <= len(v) <= 128 for v in versions):
            raise InputError("Invalid version metadata")
        if any(
            not isinstance(v, str) or not v.isidentifier() or len(v) > 128
            for v in imports
        ):
            raise InputError("Invalid Python import mapping")
        provenance = row.get("provenance", "caller-supplied")
        if not isinstance(provenance, str) or len(provenance) > 200:
            raise InputError("Invalid provenance label")
        result[name] = {
            "versions": list(dict.fromkeys(versions)),
            "import_names": list(dict.fromkeys(imports)),
            "provenance": provenance,
        }
    return result


def satisfies(declaration, version, ecosystem):
    if ecosystem == "npm":
        spec = declaration["constraint"]
        if JS_EXACT.fullmatch(spec) and JS_EXACT.fullmatch(version):
            return version == spec
        return None
    if declaration.get("direct_reference") or declaration["conditional"]:
        return None
    try:
        return Requirement(
            declaration["name"] + declaration["constraint"]
        ).specifier.contains(Version(version), prereleases=None)
    except (InvalidRequirement, InvalidVersion):
        return None


def _equal_config(left, right):
    stack = [(left, right)]
    while stack:
        a, b = stack.pop()
        if type(a) is not type(b):
            return False
        if isinstance(a, list):
            if len(a) != len(b):
                return False
            stack.extend(zip(a, b))
        elif isinstance(a, dict):
            if a.keys() != b.keys():
                return False
            stack.extend((a[k], b[k]) for k in a)
        elif a != b:
            return False
    return True


def _resolve_config(raw, path):
    value = raw
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return False, None
        value = value[part]
    return True, value


def review(
    manifest: str,
    format: str,
    imports: str = "",
    metadata: list[dict] | None = None,
    claims: list[dict] | None = None,
    local_modules: list[str] | None = None,
) -> dict[str, Any]:
    try:
        if (
            len(
                json.dumps(
                    [metadata, claims, local_modules],
                    ensure_ascii=True,
                    allow_nan=False,
                )
            )
            > MAX_BYTES * 4
        ):
            raise InputError("Auxiliary evidence exceeds supported bounds")
    except (TypeError, ValueError, RecursionError) as e:
        raise InputError("Invalid or overlarge auxiliary evidence") from e
    if not isinstance(format, str) or format not in {
        "package.json",
        "requirements.txt",
        "pyproject.toml",
    }:
        raise InputError("Invalid manifest format")
    ecosystem = "npm" if format == "package.json" else "python"
    declarations, raw, findings = {
        "package.json": parse_npm,
        "requirements.txt": parse_requirements,
        "pyproject.toml": parse_pyproject,
    }[format](manifest)
    incomplete = any(f["status"] == "unknown" for f in findings)
    observed = defaultdict(list)
    for item in declarations:
        observed[item["name"]].append(item)
    catalog = parse_metadata([] if metadata is None else metadata, ecosystem)
    local = set()
    for value in limited_list(
        [] if local_modules is None else local_modules, "local_modules"
    ):
        if not isinstance(value, str) or len(value) > 214:
            raise InputError("Invalid local module label")
        local.add(value)
    mappings = defaultdict(set)
    for name, meta in catalog.items():
        for imp in meta["import_names"]:
            mappings[imp].add(name)
    import_rows, import_issues = parse_imports(imports, ecosystem)
    findings.extend(import_issues)
    imports_result = []
    for spec, kind, line in import_rows:
        location = f"imports:{line}"
        resolved = []
        if kind == "local" or spec in local:
            status = "local"
        elif (
            kind == "builtin"
            or ecosystem == "python"
            and spec in sys.stdlib_module_names
        ):
            status = "stdlib_or_builtin"
        elif ecosystem == "npm" and kind == "package":
            resolved = [spec]
            status = (
                "declared"
                if spec in observed
                else (
                    "unknown_manifest_incomplete"
                    if incomplete
                    else "missing_declaration"
                )
            )
        elif ecosystem == "python" and kind == "absolute":
            resolved = sorted(mappings.get(spec, []))
            if len(resolved) == 1:
                status = (
                    "declared"
                    if resolved[0] in observed
                    else (
                        "unknown_manifest_incomplete"
                        if incomplete
                        else "missing_declaration"
                    )
                )
            elif len(resolved) > 1:
                status = "unknown_ambiguous_mapping"
            else:
                status = "unknown_import_mapping"
        else:
            status = "unknown_import_kind"
        imports_result.append(
            dict(import_name=spec, status=status, packages=resolved, location=location)
        )
        if status == "missing_declaration":
            findings.append(
                observation(
                    "MISSING_DECLARATION",
                    "contradicted",
                    "Observed import maps to a package not declared in the supplied manifest.",
                    "Confirm whether it is intentionally external, transitive or optional; declare it only after verifying the package.",
                    name=resolved[0],
                    location=location,
                )
            )
        elif status.startswith("unknown"):
            findings.append(
                observation(
                    "UNRESOLVED_IMPORT",
                    "unknown",
                    "Import could not be resolved against the supplied evidence.",
                    "Provide explicit import-to-distribution mapping or local-module information; do not guess a package name.",
                    name=spec,
                    location=location,
                )
            )
    # Detect definite mismatch of exact unconditional specs, never infer intersection of arbitrary ranges.
    for name, group in observed.items():
        if ecosystem == "npm":
            exact = {
                x["constraint"] for x in group if JS_EXACT.fullmatch(x["constraint"])
            }
        else:
            exact = set()
            for x in group:
                if (
                    x["conditional"]
                    or x.get("direct_reference")
                    or x["section"].startswith("project.optional-dependencies.")
                ):
                    continue
                try:
                    req = Requirement(name + x["constraint"])
                    if len(req.specifier) == 1:
                        sp = next(iter(req.specifier))
                        if (
                            sp.operator == "=="
                            and "*" not in sp.version
                            and Version(sp.version).local is None
                        ):
                            exact.add(Version(sp.version))
                except (InvalidRequirement, InvalidVersion):
                    pass
        if len(exact) > 1:
            findings.append(
                observation(
                    "CONFLICTING_EXACT_DECLARATIONS",
                    "contradicted" if ecosystem == "python" else "warning",
                    "Multiple different exact versions are declared; check whether their contexts can coexist.",
                    "Reconcile the declaration contexts and verify the intended dependency version.",
                    name=name,
                    detail={
                        "declarations": [
                            {"section": x["section"], "constraint": x["constraint"]}
                            for x in group
                        ]
                    },
                )
            )
    claims_result = []
    for idx, claim in enumerate(
        limited_list([] if claims is None else claims, "claims"), 1
    ):
        if not isinstance(claim, dict):
            raise InputError("Claim must be an object")
        kind = claim.get("kind")
        loc = f"claims:{idx}"
        if kind == "dependency":
            if set(claim) - {"kind", "name", "section", "constraint", "version"}:
                raise InputError("Unexpected dependency claim field")
            name = normalize(claim.get("name"), ecosystem)
            section = claim.get("section")
            constraint = claim.get("constraint")
            version = claim.get("version")
            if any(
                x is not None and (not isinstance(x, str) or len(x) > 500)
                for x in [section, constraint, version]
            ):
                raise InputError("Invalid dependency claim values")
            group = [
                x
                for x in observed.get(name, [])
                if section is None or section == x["section"]
            ]
            if not group:
                status = "unknown" if incomplete else "contradicted"
                code = "DECLARATION_NOT_FOUND"
                message = (
                    "Claimed declaration is absent from the supplied manifest scope."
                )
            elif constraint is not None and not any(
                x["constraint"] == constraint for x in group
            ):
                status = "contradicted"
                code = "DECLARATION_TEXT_MISMATCH"
                message = "Claimed constraint text does not match declaration."
            else:
                status = "supported"
                code = "DECLARATION_FOUND"
                message = "Declaration is present in supplied text."
            item = observation(
                code,
                status,
                message,
                "Use the manifest declaration as evidence; verify dependency behavior separately.",
                name=name,
                location=loc,
            )
            if version is not None:
                meta = catalog.get(name)
                checks = [satisfies(x, version, ecosystem) for x in group]
                mandatory_mismatch = ecosystem == "python" and any(
                    result is False
                    and (
                        section is not None
                        or not x["section"].startswith("project.optional-dependencies.")
                    )
                    for x, result in zip(group, checks)
                )
                item["detail"] = {
                    "declaration_status": status,
                    "requested_version": version,
                    "metadata_status": (
                        "listed"
                        if meta and version in meta["versions"]
                        else "unknown_not_listed"
                    ),
                    "constraint_status": (
                        "contradicted"
                        if mandatory_mismatch
                        or checks
                        and all(x is False for x in checks)
                        else (
                            "supported"
                            if checks and all(x is True for x in checks)
                            else "unknown"
                        )
                    ),
                    "provenance": meta["provenance"] if meta else None,
                }
                detail = item["detail"]
                if (
                    status == "contradicted"
                    or detail["constraint_status"] == "contradicted"
                ):
                    item.update(
                        status="contradicted",
                        message="Declaration or version constraint contradicts the supplied claim.",
                    )
                elif (
                    status != "supported"
                    or detail["constraint_status"] != "supported"
                    or detail["metadata_status"] != "listed"
                ):
                    item.update(
                        status="unknown",
                        message="Version cannot be fully verified from supplied declaration and metadata.",
                    )
                else:
                    item.update(
                        message="Version is listed in supplied metadata and matches the declaration constraint."
                    )
            claims_result.append(item)
        elif kind == "config":
            if set(claim) - {"kind", "path", "expected"}:
                raise InputError("Unexpected config claim field")
            path = claim.get("path")
            if (
                not isinstance(path, list)
                or not 1 <= len(path) <= 10
                or any(not isinstance(x, str) or len(x) > 200 for x in path)
            ):
                raise InputError("Config path must be a short array of object keys")
            if format == "requirements.txt":
                status = "unknown"
                message = "Requirements text has no config object."
            else:
                exists, actual = _resolve_config(raw, path)
                if not exists:
                    status = "contradicted"
                    message = "Config key is absent from supplied document."
                elif "expected" in claim and not _equal_config(
                    actual, claim["expected"]
                ):
                    status = "contradicted"
                    message = "Config value differs from supplied expectation."
                else:
                    status = "supported"
                    message = (
                        "Config key or expected value exists in supplied document."
                    )
            claims_result.append(
                observation(
                    "CONFIG_CLAIM",
                    status,
                    message,
                    "Check relevant official documentation separately for semantic validity.",
                    location=loc,
                    detail={"path": path},
                )
            )
        else:
            raise InputError("Unsupported claim kind")
    return dict(
        ecosystem=ecosystem,
        manifest_format=format,
        declarations=declarations,
        imports=imports_result,
        claims=claims_result,
        findings=findings[:MAX_FINDINGS],
        omitted_findings=max(0, len(findings) - MAX_FINDINGS),
        limitations=[
            "Only supplied text and caller metadata were reviewed; no registry or installed environment checked.",
            "A listed metadata version is evidence only about the supplied list, not actual availability.",
            "Python distribution mapping requires explicit caller metadata; stdlib classification uses this runtime's module list.",
            "JavaScript import extraction supports simple standalone static statements; ranges other than plain exact stable numeric versions are unknown.",
            "Python markers, direct references, optional group selection and arbitrary range intersections are not resolved.",
            "Node builtin classification uses a fixed name list, not a target-version runtime check.",
            "Configuration claims validate presence/value only, not whether a framework supports a config or API.",
        ],
    )
