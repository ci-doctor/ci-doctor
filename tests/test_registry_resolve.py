"""Loading matchers from registries: resolve, fetch, validate, rename.

Every case is offline: local registries are directories under tmp_path or the
shared `fx_registry`, and `http(s)://` goes through `httpx.MockTransport`.
"""

import contextlib
import hashlib
import logging
import sys

import httpx
import pytest
import yaml

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry import resolve as registry
from ci_doctor.matchers.registry.resolve import FILE_CAP, INDEX_CAP, load, resolve

_MATCHER = {
    "schema": 1,
    "role": "tool",
    "description": "A matcher written for the registry loading tests.",
    "tags": ["python"],
    "match": {"regex": "^boom"},
}
_SHA = "0" * 64


def _sha(body: bytes) -> str:
    """The index's hash of a file's bytes."""
    return hashlib.sha256(body).hexdigest()


def _cfg(include, **registries):
    """A `matchers:` block over the given registries."""
    return MatchersConfig(registries=registries, include=include)


def _registry(root, matchers=(), bundles=None, index=None):
    """Write a registry by hand, so it can break rules `registry index` would refuse.

    Args:
        root: The registry directory.
        matchers: Matcher names to write (or `{name: mapping}` to control the file).
        bundles: `{name: [include, ...]}`.
        index: A replacement index document, written as-is.

    Returns:
        The directory, as a string.
    """
    files = matchers if isinstance(matchers, dict) else {m: {"id": m, **_MATCHER} for m in matchers}
    doc = {"schema": 1, "matchers": {}, "bundles": {}}
    for name, body in files.items():
        path = root / "matchers" / "python" / name / "matcher.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(body))
        doc["matchers"][name] = {
            "path": path.relative_to(root).as_posix(),
            "sha256": _sha(path.read_bytes()),
            "description": "d",
        }
    for name, include in (bundles or {}).items():
        path = root / "bundles" / f"{name}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump({"id": name, "description": "A bundle for the loading tests.", "include": include})
        )
        doc["bundles"][name] = {
            "path": f"bundles/{name}.yaml",
            "sha256": _sha(path.read_bytes()),
            "description": "d",
        }
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.yaml").write_text(yaml.safe_dump(index if index is not None else doc))
    return str(root)


def _http(files, base="https://reg.test/m/", **headers_by_path):
    """A client whose transport serves `files` (`{relative path: text}`) under `base`."""

    def handler(request):
        url = str(request.url)
        if url in headers_by_path:
            status, location = headers_by_path[url]
            return httpx.Response(status, headers={"location": location})
        rel = url.removeprefix(base)
        if url.startswith(base) and rel in files:
            return httpx.Response(200, text=files[rel])
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _files(root):
    """A registry directory as `{relative path: text}`, for an HTTP mock."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes().decode() for p in root.rglob("*.yaml")
    }  # as hashed


# --- resolution ------------------------------------------------------------------


def test_a_nested_bundle_flattens_and_ids_carry_the_alias(fx_registry):
    """`all` -> `python` -> two matchers, renamed `alias/id`."""
    matchers = load(_cfg(["fx/all"], fx=str(fx_registry)))
    assert [m.id for m in matchers] == ["fx/pytest", "fx/python_traceback"]


def test_a_matcher_listed_directly_and_in_a_bundle_loads_once(fx_registry):
    """Dedupe by `alias/name`: the direct listing keeps its place."""
    matchers = load(_cfg(["fx/pytest", "fx/python"], fx=str(fx_registry)))
    assert [m.id for m in matchers] == ["fx/pytest", "fx/python_traceback"]


def test_resolve_records_how_each_matcher_got_in(fx_registry):
    """`matchers list` shows the bundle a matcher came through, or `direct`."""
    resolved = resolve(_cfg(["fx/pytest", "fx/all"], fx=str(fx_registry)))
    assert resolved.matchers == {"fx/pytest": "direct", "fx/python_traceback": "fx/all"}


def test_the_same_bare_id_from_two_registries_is_two_matchers(tmp_path):
    """`a/x` and `b/x` are distinct; extract merges their windows if they overlap."""
    a, b = _registry(tmp_path / "a", ["x"]), _registry(tmp_path / "b", ["x"])
    assert [m.id for m in load(_cfg(["a/x", "b/x"], a=a, b=b))] == ["a/x", "b/x"]


def test_a_bundle_cycle_is_a_setup_error(tmp_path):
    """Hand-written index: `registry index` would refuse to build it."""
    reg = _registry(tmp_path, ["x"], bundles={"p": ["q"], "q": ["p"]})
    with pytest.raises(SetupError, match="bundle cycle: r/p -> r/q -> r/p"):
        load(_cfg(["r/p"], r=reg))


def test_nesting_deeper_than_five_is_a_setup_error(tmp_path):
    """b1 -> b2 -> ... -> b6 -> x."""
    bundles = {f"b{i}": [f"b{i + 1}"] for i in range(1, 6)} | {"b6": ["x"]}
    with pytest.raises(SetupError, match="nests deeper than 5"):
        load(_cfg(["r/b1"], r=_registry(tmp_path, ["x"], bundles=bundles)))


def test_an_empty_include_says_how_to_pick_matchers():
    """The exact next step, before anything is fetched."""
    with pytest.raises(
        SetupError,
        match=r"Remove it to run every official matcher, or run `ci-doctor matchers add official/<name>`",
    ):
        load(_cfg([], official="https://matchers.cidoc.dev/"))


def test_an_unknown_alias_lists_the_configured_ones(fx_registry):
    """A typo in the alias names what exists."""
    with pytest.raises(SetupError, match="unknown registry 'acme'.*configured: fx"):
        load(_cfg(["acme/pytest"], fx=str(fx_registry)))


def test_an_unknown_name_suggests_the_closest(tmp_path, fx_registry):
    """`pytset` is one transposition from `pytest`."""
    with pytest.raises(SetupError, match="did you mean fx/pytest"):
        load(_cfg(["fx/pytset"], fx=str(fx_registry)))


# --- locations and transports ----------------------------------------------------


@pytest.mark.parametrize("form", ["{p}", "{p}/", "{uri}", "{uri}/"])
def test_a_local_registry_by_path_or_file_url(form, fx_registry):
    """Bare paths and `file://`, with or without the trailing slash, need no network."""
    location = form.format(p=fx_registry, uri=fx_registry.as_uri())
    assert len(load(_cfg(["fx/all"], fx=location))) == 2


@pytest.mark.parametrize(
    "location", ["https://reg.test/m/index.yaml", "/srv/matchers/index.yaml", "/srv/matchers/index.yaml/"]
)
def test_a_location_naming_the_index_file_is_refused(location):
    """Point at the folder; ci-doctor appends `index.yaml` itself."""
    with pytest.raises(SetupError, match="point at the registry folder"):
        load(_cfg(["r/x"], r=location))


def test_an_unsupported_scheme_is_refused():
    """Only paths, `file://` and `http(s)://`."""
    with pytest.raises(SetupError, match="unsupported scheme 'ftp'"):
        load(_cfg(["r/x"], r="ftp://reg.test/m/"))


def test_an_https_registry_loads_through_the_shared_client(fx_registry):
    """The trailing slash is added, so `index.yaml` joins under the folder."""
    matchers = load(_cfg(["fx/all"], fx="https://reg.test/m"), client=_http(_files(fx_registry)))
    assert [m.id for m in matchers] == ["fx/pytest", "fx/python_traceback"]


@pytest.mark.parametrize("served", [False, True])
def test_official_can_be_any_copy_of_the_registry(served, fx_registry):
    """A plain clone or a server of one stands in for `official`: no signature is asked for."""
    location = "https://reg.test/m/" if served else str(fx_registry)
    client = _http(_files(fx_registry)) if served else None
    assert len(load(_cfg(["official/all"], official=location), client=client)) == 2


def test_a_plain_http_registry_loads_and_warns(caplog, fx_registry):
    """Allowed — an internal server without TLS is the user's call — but never silently."""
    client = _http(_files(fx_registry), base="http://reg.internal/m/")
    with caplog.at_level(logging.WARNING, logger="ci_doctor.matchers"):
        assert len(load(_cfg(["fx/all"], fx="http://reg.internal/m/"), client=client)) == 2
    assert any("unencrypted" in r.getMessage() for r in caplog.records)


def test_a_redirect_may_not_downgrade_https():
    """A registry the user put on https stays on https."""
    client = _http({}, **{"https://reg.test/m/index.yaml": (302, "http://reg.test/m/index.yaml")})
    with pytest.raises(SetupError, match="redirect from https"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)


def test_a_redirect_to_another_host_is_followed_with_a_warning(caplog, fx_registry):
    """Pages to a custom domain, an S3 region, a CDN: allowed, but never silently."""
    files = _files(fx_registry)
    served = {f"reg.test/m/{k}": v for k, v in files.items()} | {"cdn.test/m/index.yaml": files["index.yaml"]}
    client = _http(
        served, base="https://", **{"https://reg.test/m/index.yaml": (301, "https://cdn.test/m/index.yaml")}
    )
    with caplog.at_level(logging.WARNING, logger="ci_doctor.matchers"):
        assert len(load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)) == 2
    assert any("another host" in r.getMessage() for r in caplog.records)


def test_a_redirect_on_the_same_host_is_followed(fx_registry):
    """A moved folder on the same host still works."""
    files = {f"v2/{k}": v for k, v in _files(fx_registry).items()}
    client = _http(
        files, base="https://reg.test/", **{"https://reg.test/m/index.yaml": (301, "/v2/index.yaml")}
    )
    # Only the index is redirected; every other file is fetched under the configured folder.
    files.update({f"m/{k}": v for k, v in _files(fx_registry).items()})
    assert len(load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)) == 2


@pytest.mark.parametrize("to", ["http://cdn.test/i?sig=s3cret", "https://cdn.test/i?sig=s3cret"])
def test_a_redirect_to_a_signed_address_never_prints_it(caplog, to):
    """Refused or only warned about, the signature stays out of the job log."""
    with pytest.raises(SetupError) as err:
        load(
            _cfg(["fx/all"], fx="https://reg.test/m/"),
            client=_http({}, **{"https://reg.test/m/index.yaml": (302, to)}),
        )
    assert "s3cret" not in str(err.value) + caplog.text
    assert "cdn.test" in str(err.value) + caplog.text


def test_a_redirect_to_no_address_is_a_setup_error():
    """A crash instead would make `analyze` exit 0 on a broken registry."""
    client = _http({}, **{"https://reg.test/m/index.yaml": (302, "https://[bad/")})
    with pytest.raises(SetupError, match="not a web address"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)


@pytest.mark.parametrize(
    ("index", "why"),
    [
        ("<html>Please: log in</html>", "not a registry index"),
        ("", "not a registry index"),
        ("schema: 2\n", r"needs a newer ci-doctor \(format 2\)"),
        ("schema: 1\nnew: {}\n", "unknown key new"),
        ("schema: 1\nmatchers: {X: {path: x.yaml}}\n", r"matchers\.X.* \(and \d more\)"),
    ],
)
def test_an_unusable_index_is_explained_in_plain_words(index, why):
    """A login page, an empty file, a newer format, a mistake: no validation library's words."""
    with pytest.raises(SetupError, match=why) as err:
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=_http({"index.yaml": index}))
    assert "pydantic" not in str(err.value) and "\n" not in str(err.value)


@pytest.mark.parametrize("missing", ["index.yaml", "matchers/python/pytest/matcher.yaml"])
def test_a_404_names_the_registry_and_the_file(missing, fx_registry):
    """Unreachable index and missing matcher file both stop the setup."""
    files = _files(fx_registry)
    del files[missing]
    with pytest.raises(SetupError, match=rf"registry 'fx' .*{missing}.*HTTP 404"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=_http(files))


def test_a_file_edited_after_indexing_fails_setup(tmp_path):
    """The index's sha256 is checked: an edited or swapped file is refused, naming both hashes."""
    location = _registry(tmp_path, ["x"])
    path = tmp_path / "matchers/python/x/matcher.yaml"
    path.write_text(path.read_text().replace("^boom", "^bang"))
    expected = r"registry 'r' .*matchers/python/x/matcher.yaml has sha256 [0-9a-f]{12}…, but the index lists [0-9a-f]{12}…"
    with pytest.raises(SetupError, match=expected):
        load(_cfg(["r/x"], r=location))


@pytest.mark.parametrize(
    ("rel", "change"),
    [
        ("matchers/python/pytest/matcher.yaml", lambda text: text[: len(text) // 2]),
        ("bundles/all.yaml", lambda text: text + "# appended on the way\n"),
    ],
    ids=["truncated matcher", "altered bundle"],
)
def test_a_served_file_that_differs_from_its_index_hash_fails_setup(rel, change, fx_registry):
    """A short read or an altered file over http fails before it is parsed, matcher or bundle alike."""
    files = _files(fx_registry)
    files[rel] = change(files[rel])
    with pytest.raises(SetupError, match=f"registry 'fx' .*{rel} has sha256"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=_http(files))


def test_an_unreachable_registry_is_a_setup_error():
    """A transport failure is named, not a traceback."""

    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(SetupError, match="registry 'fx' .*Can't reach reg.test") as err:
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)
    assert "ci-doctor registry mirror" in str(err.value)  # how to go on without internet


def test_a_timeout_without_a_message_is_still_explained():
    """A timeout carries no text; the error still says what happened."""

    def slow(request):
        raise httpx.ReadTimeout("", request=request)

    client = httpx.Client(transport=httpx.MockTransport(slow))
    with pytest.raises(SetupError, match="reg.test isn't answering"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)


def test_a_missing_local_registry_is_a_setup_error(tmp_path):
    """Same message shape as the network case."""
    with pytest.raises(SetupError, match="registry 'r' .*no such folder"):
        load(_cfg(["r/x"], r=str(tmp_path / "nowhere")))
    with pytest.raises(SetupError, match="no index.yaml.*ci-doctor registry index"):
        load(_cfg(["r/x"], r=str(tmp_path)))


def test_credentials_in_a_location_are_redacted():
    """A setup error lands in the job log; the token must not."""
    with pytest.raises(SetupError) as exc:
        load(_cfg(["fx/all"], fx="https://bot:s3cret@reg.test/m/"), client=_http({}))
    assert "s3cret" not in str(exc.value)
    assert "https://***@reg.test/m/" in str(exc.value)


# --- bounds ----------------------------------------------------------------------


def test_an_oversized_index_is_cut_off_while_streaming():
    """Bounded memory: the body is abandoned past the cap, not parsed."""
    client = _http({"index.yaml": "#" * (INDEX_CAP + 1)})
    with pytest.raises(SetupError, match="over the 1048576-byte cap"):
        load(_cfg(["fx/all"], fx="https://reg.test/m/"), client=client)


def test_an_oversized_matcher_file_is_refused(tmp_path):
    """Local files are checked by size before they are read."""
    reg = _registry(tmp_path, ["x"])
    (tmp_path / "matchers/python/x/matcher.yaml").write_text("#" * (FILE_CAP + 1))
    with pytest.raises(SetupError, match="over the 65536-byte cap"):
        load(_cfg(["r/x"], r=reg))


def test_an_alias_bomb_index_is_refused(tmp_path):
    """Anchors and aliases are refused outright, however small the file."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "index.yaml").write_text("a: &a [x, x]\nb: &b [*a, *a]\nschema: 1\n")
    with pytest.raises(SetupError, match="anchors and aliases"):
        load(_cfg(["r/x"], r=str(root)))


@pytest.mark.parametrize(
    "path", ["../outside.yaml", "/etc/passwd.yaml", "https://evil.test/x.yaml", "%2e%2e/%2e%2e/x.yaml"]
)
def test_an_index_path_cannot_leave_the_registry(tmp_path, path):
    """A hostile index can't make ci-doctor read `/etc` or fetch another host."""
    doc = {"schema": 1, "matchers": {"x": {"path": path, "sha256": _SHA, "description": "d"}}}
    with pytest.raises(SetupError, match="index.yaml"):
        load(_cfg(["r/x"], r=_registry(tmp_path, index=doc)))


@pytest.mark.skipif(
    sys.platform == "win32", reason="creating a symlink on Windows needs a privilege CI runners lack"
)
def test_a_symlink_cannot_leave_a_local_registry(tmp_path):
    """The path text passes; the real path does not."""
    (tmp_path / "secret.yaml").write_text(yaml.safe_dump({"id": "x", **_MATCHER}))
    reg = _registry(tmp_path / "r", ["x"])
    target = tmp_path / "r/matchers/python/x/matcher.yaml"
    target.unlink()
    target.symlink_to(tmp_path / "secret.yaml")
    with pytest.raises(SetupError, match="outside the registry"):
        load(_cfg(["r/x"], r=reg))


def test_a_matcher_breaking_a_field_rule_is_refused_at_load(tmp_path):
    """A self-hosted registry may never have run `verify`; the load-time rules still hold."""
    reg = _registry(
        tmp_path, {"x": {"id": "x", **_MATCHER, "description": "Hidden \u202e text in a description."}}
    )
    with pytest.raises(SetupError, match="printable ASCII"):
        load(_cfg(["r/x"], r=reg))


def test_a_matcher_whose_id_disagrees_with_its_index_name_is_refused(tmp_path):
    """The index says `x`; the file says `y`: one of them is lying."""
    reg = _registry(tmp_path, {"x": {"id": "y", **_MATCHER}})
    with pytest.raises(SetupError, match="does not match its index name 'x'"):
        load(_cfg(["r/x"], r=reg))


def test_nesting_is_still_bounded_when_the_inner_bundle_was_expanded_first(tmp_path):
    """b2 alone nests 5 deep; reached again through b1 it is 6, memo or not."""
    bundles = {f"b{i}": [f"b{i + 1}"] for i in range(1, 6)} | {"b6": ["x"]}
    with pytest.raises(SetupError, match="nests deeper than 5"):
        resolve(_cfg(["r/b2", "r/b1"], r=_registry(tmp_path, ["x"], bundles=bundles)))


def test_diamond_bundles_are_expanded_once_each(tmp_path, monkeypatch):
    """Five levels of four bundles, each including all four below: linear, not 4**5."""
    bundles = {f"l{i}_{j}": [f"l{i + 1}_{k}" for k in range(4)] for i in range(4) for j in range(4)}
    bundles |= {f"l4_{j}": ["x", "y"] for j in range(4)}
    cfg = _cfg(["r/l0_0", "r/x"], r=_registry(tmp_path, ["x", "y"], bundles=bundles))
    calls = 0
    real = registry._expand

    def counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(registry, "_expand", counting)
    assert resolve(cfg).matchers == {"r/x": "r/l0_0", "r/y": "r/l0_0"}
    assert calls < 100


def test_each_bundle_and_matcher_file_is_fetched_once(tmp_path, monkeypatch):
    """Bundles are prefetched a level at a time and matchers in parallel; nothing is read twice."""
    bundles = {"top": ["mid", "x"], "mid": ["leaf", "y"], "leaf": ["x", "y"]}
    cfg = _cfg(["r/top"], r=_registry(tmp_path, ["x", "y"], bundles=bundles))
    seen = []
    real = registry.fetch_file

    def counting(alias, location, rel, **kwargs):
        seen.append(rel)
        return real(alias, location, rel, **kwargs)

    monkeypatch.setattr(registry, "fetch_file", counting)
    assert [m.id for m in load(cfg)] == ["r/x", "r/y"]  # include order survives the parallel fetch
    assert len(seen) == len(set(seen)) == 5  # 3 bundles, 2 matchers; the index is read on its own path


def test_the_fetch_settings_come_from_the_config(monkeypatch):
    """`matchers.timeout_seconds` and `fetch_workers` reach the HTTP client."""
    seen = {}
    monkeypatch.setattr(registry.httpx, "Client", lambda **kw: seen.update(kw) or contextlib.nullcontext())
    with registry.session(MatchersConfig(timeout_seconds=3, fetch_workers=16)):
        pass
    assert seen["timeout"] == 3
    assert seen["limits"].max_connections == 16


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFOs")
def test_a_local_registry_file_that_is_not_regular_is_refused(tmp_path):
    """A FIFO at a matcher path would block the read forever; the cap check alone can't see it."""
    import os

    reg = _registry(tmp_path, ["x"])
    path = tmp_path / "matchers/python/x/matcher.yaml"
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(SetupError, match="is not a regular file"):
        load(_cfg(["r/x"], r=reg))
