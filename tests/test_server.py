"""Unit-Tests für die Server-Tools und das Netzwerk-Binding (SEC-016)."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from structlog.testing import capture_logs

import openlex_mcp.server as srv

# ---------------------------------------------------------------------------
# Tool-Handler (Cache via Fixture injiziert)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_laws_returns_hits(server_with_cache):
    resp = await srv.zhlaw_search_laws(srv.SearchLawsInput(query="Elternrat"))
    assert resp.result_type == "law_summaries"
    assert resp.provenance == "cache"
    assert resp.count >= 1
    assert any(law.sr_number == "412.100" for law in resp.results)
    assert "rcds/swiss_legislation" in resp.source  # provenance text


@pytest.mark.asyncio
async def test_search_laws_no_hits_gives_tips(server_with_cache):
    resp = await srv.zhlaw_search_laws(srv.SearchLawsInput(query="Raumfahrt"))
    assert resp.count == 0
    assert resp.results == []
    assert "Keine Gesetze gefunden" in resp.message


@pytest.mark.asyncio
async def test_get_law_by_abbreviation(server_with_cache):
    resp = await srv.zhlaw_get_law(srv.GetLawInput(identifier="VSG"))
    assert resp.result_type == "law_detail"
    assert resp.count == 1
    assert resp.results[0].title == "Volksschulgesetz"
    assert resp.results[0].abbreviation == "VSG"


@pytest.mark.asyncio
async def test_get_law_not_found(server_with_cache):
    resp = await srv.zhlaw_get_law(srv.GetLawInput(identifier="XYZ"))
    assert resp.count == 0
    assert "nicht gefunden" in resp.message


@pytest.mark.asyncio
async def test_get_law_includes_content_and_truncation_flag(server_with_cache):
    resp = await srv.zhlaw_get_law(srv.GetLawInput(identifier="VSG", include_content=True))
    assert resp.results[0].content is not None
    assert resp.results[0].content_truncated is False  # sample text is short


@pytest.mark.asyncio
async def test_get_article_extracts(server_with_cache):
    resp = await srv.zhlaw_get_article(
        srv.GetArticleInput(law_identifier="VSG", article_number="28")
    )
    assert resp.result_type == "articles"
    assert resp.count == 1
    art = resp.results[0]
    assert art.number == "28"
    assert "Elternrat" in art.content
    assert art.law == "VSG"


@pytest.mark.asyncio
async def test_list_laws_active_only(server_with_cache):
    resp = await srv.zhlaw_list_laws(srv.ListLawsInput(active_only=True))
    srs = {law.sr_number for law in resp.results}
    assert "412.100" in srs
    assert "999.9" not in srs  # aufgehoben


@pytest.mark.asyncio
async def test_search_articles(server_with_cache):
    resp = await srv.zhlaw_search_articles(
        srv.SearchArticlesInput(law_identifier="VSG", query="Eltern")
    )
    assert resp.count >= 1
    assert any(a.number == "28" for a in resp.results)


# ---------------------------------------------------------------------------
# SDK-003: context injection — progress reports
# ---------------------------------------------------------------------------


def _ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.info = AsyncMock()
    ctx.warning = AsyncMock()
    ctx.report_progress = AsyncMock()
    return ctx


@pytest.mark.asyncio
async def test_update_cache_reports_progress_ohne_logging(server_with_cache, monkeypatch):
    """SDK-003: der Kontext wird bedient — mit gestubbtem Download.

    Vorher rief dieser Test `load_from_huggingface` ungebremst auf und lud ~970
    Gesetze wirklich von HuggingFace: 12-15 s, und das in jedem der drei
    Matrix-Jobs eines Laufs, der `-m "not live"` heisst. Den echten Download
    deckt `test_live.py::test_live_update_cache` bereits ab, dort gehoert er
    hin.

    Die alte Statuszusicherung nahm jeden Wert an, den der Code erzeugen kann —
    `server.py` klemmt alles Unbekannte auf `"unknown"`, und `"error"` stand mit
    in der Liste. Sie konnte deshalb nicht fallen, mit Netz so wenig wie ohne.
    Hier steht jetzt der eine erwartete Wert.
    """
    ctx = _ctx()

    def _fake_load(force: bool = False) -> dict:
        return {"loaded": 970, "total": 970, "duration_s": 1.5, "status": "ok"}

    monkeypatch.setattr(srv._cache, "load_from_huggingface", _fake_load)

    resp = await srv.zhlaw_update_cache(ctx, srv.UpdateCacheInput(force=False))

    # Spec 2026-07-28 kuendigt die Logging-Faehigkeit ab (SEP-2577); was der
    # Client wissen muss, steht im Resultat.
    ctx.info.assert_not_called()
    ctx.warning.assert_not_called()
    # Start und Abschluss werden gemeldet.
    assert ctx.report_progress.call_count >= 2
    assert resp.result_type == "cache_status"
    assert resp.count == 1
    assert resp.results[0].status == "ok"
    assert resp.results[0].total == 970


@pytest.mark.asyncio
async def test_update_cache_ohne_force_laedt_einen_frischen_cache_nicht_neu(
    server_with_cache, mark_fresh
):
    """Der `cache_fresh`-Zweig, und zwar ueber die echte `is_fresh()`-Logik.

    Nichts ist hier gestubbt ausser der Uhr im Zeitstempel: Der Cache traegt
    ein `last_update` von jetzt, `force=False` darf ihn deshalb nicht neu
    laden. Wuerde er es doch, schluege der Wachhund aus `conftest.py` an —
    `load_dataset` ist im Unit-Lauf gesperrt.
    """
    mark_fresh(srv._cache)
    ctx = _ctx()

    resp = await srv.zhlaw_update_cache(ctx, srv.UpdateCacheInput(force=False))

    assert resp.results[0].status == "cache_fresh"
    assert resp.results[0].total == srv._cache.count_laws()


# ---------------------------------------------------------------------------
# Input-Validation (SEC-018)
# ---------------------------------------------------------------------------


def test_search_input_rejects_unknown_field():
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="x", unknown="y")


def test_search_input_rejects_out_of_range_limit():
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="x", limit=999)


def test_search_input_rejects_limit_below_min():
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="x", limit=0)


def test_search_input_rejects_over_length_query():
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="x" * 501)


def test_search_input_rejects_over_length_sr_prefix():
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="test", sr_prefix="1" * 21)


def test_list_laws_rejects_negative_offset():
    with pytest.raises(Exception):
        srv.ListLawsInput(offset=-1)


def test_get_law_rejects_over_length_identifier():
    with pytest.raises(Exception):
        srv.GetLawInput(identifier="x" * 51)


def test_metadata_input_rejects_bad_sr_number():
    with pytest.raises(Exception):
        srv.GetLawMetadataInput(sr_number="not-a-number")


def test_search_input_strict_rejects_string_for_int_limit():
    # SEC-018: strict=True prevents coercion of "20" (str) → 20 (int).
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="test", limit="20")  # type: ignore[arg-type]


def test_search_input_strict_rejects_int_for_bool():
    # SEC-018: strict=True prevents coercion of 1 (int) → True (bool).
    with pytest.raises(Exception):
        srv.SearchLawsInput(query="test", active_only=1)  # type: ignore[arg-type]


def test_protocol_error_missing_required_arg_rejected():
    # OBS-001 (protocol-error path): malformed args are rejected at the schema
    # boundary before any tool logic runs (the lowlevel server turns this into
    # an isError result rather than executing the tool).
    with pytest.raises(Exception):
        srv.GetArticleInput(law_identifier="VSG")  # article_number fehlt


# ---------------------------------------------------------------------------
# OBS-001 / OBS-002: execution errors are masked isError results, not leaks
# ---------------------------------------------------------------------------


def _boom(*_args, **_kwargs):
    raise RuntimeError("DB locked at /secret/path/zhlex_cache.db")


@pytest.mark.asyncio
async def test_execution_error_raises_masked_toolerror(server_with_cache, cache, monkeypatch):
    monkeypatch.setattr(cache, "search_fulltext", _boom)
    with pytest.raises(ToolError) as excinfo:
        await srv.zhlaw_search_laws(srv.SearchLawsInput(query="Eltern"))
    msg = str(excinfo.value)
    # No internals reach the LLM-facing error message.
    assert "secret" not in msg.lower()
    assert "RuntimeError" not in msg
    assert "DB locked" not in msg
    # But the actionable context is preserved.
    assert "Volltextsuche" in msg


@pytest.mark.asyncio
async def test_execution_error_logs_structured_context(server_with_cache, cache, monkeypatch):
    # OBS-003: the original error is logged via structlog with bound per-call
    # context (tool name + correlation id) and exception info — masked from the
    # LLM-facing result.
    monkeypatch.setattr(cache, "search_fulltext", _boom)
    with capture_logs() as logs:
        with pytest.raises(ToolError):
            await srv.zhlaw_search_laws(srv.SearchLawsInput(query="Eltern"))
    failed = [e for e in logs if e.get("event") == "tool_execution_failed"]
    assert failed, "expected a tool_execution_failed log event"
    entry = failed[0]
    assert entry["tool"] == "zhlaw_search_laws"
    assert "correlation_id" in entry
    assert entry["log_level"] == "error"
    assert entry["context"] == "Volltextsuche"


@pytest.mark.asyncio
async def test_not_found_is_a_normal_result_not_an_error(server_with_cache):
    # ARCH-003 / OBS-001: a legitimate "no results" is a normal result with
    # guidance, NOT an isError — so it must not raise.
    resp = await srv.zhlaw_get_law(srv.GetLawInput(identifier="DOESNOTEXIST"))
    assert resp.count == 0
    assert "nicht gefunden" in resp.message


# ---------------------------------------------------------------------------
# ARCH-004 / SCALE-001: Settings and MCP_TRANSPORT
# ---------------------------------------------------------------------------


def test_settings_defaults(monkeypatch):
    monkeypatch.delenv("MCP_HOST", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("MCP_CORS_ORIGINS", raising=False)
    s = srv.Settings()
    assert s.mcp_host == "127.0.0.1"
    assert s.mcp_port == 8000
    assert s.mcp_transport == "stdio"
    assert s.cors_origins_list == []


def test_settings_reads_env_vars(monkeypatch):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_PORT", "9000")
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("MCP_CORS_ORIGINS", "https://claude.ai,https://example.ch")
    s = srv.Settings()
    assert s.mcp_host == "0.0.0.0"
    assert s.mcp_port == 9000
    assert s.mcp_transport == "streamable-http"
    assert "https://claude.ai" in s.cors_origins_list
    assert "https://example.ch" in s.cors_origins_list


def test_settings_rejects_invalid_transport(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "websocket")
    with pytest.raises(Exception):
        srv.Settings()


# ---------------------------------------------------------------------------
# ARCH-012: protocol version pinned
# ---------------------------------------------------------------------------


def test_mcp_protocol_version_constant_present():
    assert hasattr(srv, "MCP_PROTOCOL_VERSION")
    # Sanity-check: must look like a date-format version string.
    assert len(srv.MCP_PROTOCOL_VERSION) == 10
    assert srv.MCP_PROTOCOL_VERSION.count("-") == 2


# ---------------------------------------------------------------------------
# SEC-022: tool namespace prefix
# ---------------------------------------------------------------------------


def test_tool_names_carry_openlex_namespace_prefix():
    # All registered tool names must start with 'openlex__'.
    tools = srv.mcp._tool_manager._tools
    for name in tools:
        assert name.startswith("openlex__"), f"Tool '{name}' missing 'openlex__' prefix"


# ---------------------------------------------------------------------------
# SEC-016: 0.0.0.0-Binding-Prevention
# ---------------------------------------------------------------------------


def test_default_http_host_is_localhost(monkeypatch):
    monkeypatch.delenv("MCP_HOST", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)
    monkeypatch.setattr(srv.sys, "argv", ["openlex-mcp", "--http"])
    host, port = srv._resolve_http_host_port()
    assert host == "127.0.0.1"
    assert port == 8000


def test_env_overrides_host_and_port(monkeypatch):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_PORT", "9001")
    monkeypatch.setattr(srv.sys, "argv", ["openlex-mcp", "--http"])
    host, port = srv._resolve_http_host_port()
    assert host == "0.0.0.0"
    assert port == 9001


def test_cli_arg_overrides_env(monkeypatch):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    monkeypatch.setattr(
        srv.sys, "argv", ["openlex-mcp", "--http", "--host", "127.0.0.1", "--port", "7000"]
    )
    host, port = srv._resolve_http_host_port()
    assert host == "127.0.0.1"
    assert port == 7000


def test_warn_on_public_binding_outside_container(monkeypatch, caplog):
    monkeypatch.setattr(srv, "_in_container", lambda: False)
    with caplog.at_level(logging.WARNING):
        srv._warn_on_public_binding("0.0.0.0")
    assert any("NeighborJack" in r.message for r in caplog.records)


def test_no_warning_for_localhost(monkeypatch, caplog):
    monkeypatch.setattr(srv, "_in_container", lambda: False)
    with caplog.at_level(logging.WARNING):
        srv._warn_on_public_binding("127.0.0.1")
    assert not caplog.records


def test_no_warning_when_in_container(monkeypatch, caplog):
    monkeypatch.setattr(srv, "_in_container", lambda: True)
    with caplog.at_level(logging.WARNING):
        srv._warn_on_public_binding("0.0.0.0")
    assert not caplog.records


# ---------------------------------------------------------------------------
# SDK-001: lifespan manages the shared HTTP client
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lifespan_creates_and_closes_shared_client():
    import openlex_mcp.api_client as ac

    assert ac._client is None
    async with srv.app_lifespan(srv.mcp) as ctx:
        assert isinstance(ctx, srv.AppContext)
        assert ac._client is not None
        assert ac._client.is_closed is False
    # Cleanup on lifespan exit.
    assert ac._client is None


# ---------------------------------------------------------------------------
# SDK-004: CORS exposes Mcp-Session-Id, no wildcard origin
# ---------------------------------------------------------------------------


def _cors_kwargs(app):
    cors = [mw for mw in app.user_middleware if mw.cls.__name__ == "CORSMiddleware"]
    assert cors, "CORSMiddleware not configured on the HTTP app"
    return cors[0].kwargs


def test_http_app_cors_exposes_session_header(monkeypatch):
    monkeypatch.delenv("MCP_CORS_ORIGINS", raising=False)
    kwargs = _cors_kwargs(srv._build_http_app())
    assert "Mcp-Session-Id" in kwargs["expose_headers"]
    assert "Mcp-Session-Id" in kwargs["allow_headers"]
    # SDK-004: no wildcard origin by default.
    assert kwargs["allow_origins"] == []


def test_http_app_cors_origins_from_env(monkeypatch):
    monkeypatch.setenv("MCP_CORS_ORIGINS", "https://claude.ai, https://example.ch")
    kwargs = _cors_kwargs(srv._build_http_app())
    assert "https://claude.ai" in kwargs["allow_origins"]
    assert "https://example.ch" in kwargs["allow_origins"]
    assert "*" not in kwargs["allow_origins"]


# ---------------------------------------------------------------------------
# Tool 7: ein 404 von zh.ch gegen den Bestand
# ---------------------------------------------------------------------------


def _stub_metadata(monkeypatch, result: dict) -> AsyncMock:
    stub = AsyncMock(return_value=result)
    monkeypatch.setattr(srv.api_client, "fetch_zhlex_metadata", stub)
    return stub


@pytest.mark.asyncio
async def test_metadata_gibt_den_bestand_als_zeugen_weiter(server_with_cache, monkeypatch):
    stub = _stub_metadata(monkeypatch, {"found": True, "page_title": "Volksschulgesetz"})
    with capture_logs() as logs:
        await srv.zhlaw_get_law_metadata(srv.GetLawMetadataInput(sr_number="412.100"))
    assert stub.await_args.kwargs == {"im_bestand": True}
    # Ein glatter Erfolg ist kein Ereignis.
    assert not [e for e in logs if e.get("event") == "metadata_recovered_after_404"]


@pytest.mark.asyncio
async def test_metadata_ohne_bestandseintrag_hat_keinen_zeugen(server_with_cache, monkeypatch):
    stub = _stub_metadata(monkeypatch, {"found": False, "message": "nicht gefunden"})
    await srv.zhlaw_get_law_metadata(srv.GetLawMetadataInput(sr_number="998.123"))
    assert stub.await_args.kwargs == {"im_bestand": False}


@pytest.mark.asyncio
async def test_die_diagnose_geht_ins_log_nicht_ins_ergebnis(server_with_cache, monkeypatch):
    diag = {
        "attempts": [{"status": 404, "backend": "C660"}] * 3,
        "headers": {"content-length": "0"},
        "body_bytes": 0,
    }
    _stub_metadata(
        monkeypatch,
        {"found": False, "status": 404, "error": "HTTP 404 trotz Bestand", "diagnostics": diag},
    )
    with capture_logs() as logs:
        resp = await srv.zhlaw_get_law_metadata(srv.GetLawMetadataInput(sr_number="412.100"))
    entry = [e for e in logs if e.get("event") == "metadata_unavailable"]
    assert entry, "kein metadata_unavailable im Log"
    assert entry[0]["diagnostics"] == diag
    dump = resp.model_dump_json()
    assert "C660" not in dump
    assert "diagnostics" not in dump


@pytest.mark.asyncio
async def test_eine_gerettete_abfrage_wird_geloggt(server_with_cache, monkeypatch):
    """Ob die Wiederholung hilft, war bis jetzt ungemessen. Diese Zeile misst es."""
    diag = {"attempts": [{"status": 404}, {"status": 200}]}
    _stub_metadata(
        monkeypatch, {"found": True, "page_title": "Volksschulgesetz", "diagnostics": diag}
    )
    with capture_logs() as logs:
        resp = await srv.zhlaw_get_law_metadata(srv.GetLawMetadataInput(sr_number="412.100"))
    assert resp.results[0].found is True
    recovered = [e for e in logs if e.get("event") == "metadata_recovered_after_404"]
    assert recovered, "die gerettete Abfrage hinterliess keine Spur"
    assert recovered[0]["diagnostics"] == diag


@pytest.mark.asyncio
async def test_ein_bleibender_404_erreicht_das_modell_als_widerspruch(
    server_with_cache, monkeypatch
):
    """Der Fall vom 30.11.2026, ganz durchgespielt: Werkzeug, Client und Schleife.

    Vorher stand im Ergebnis «Gesetz 412.100 nicht auf zh.ch gefunden», neben
    ``cached_title='Volksschulgesetz'``, also ein Widerspruch im selben Objekt.
    """
    calls: list[int] = []

    async def _immer_404(_client, url):
        calls.append(1)
        return httpx.Response(404, request=httpx.Request("GET", url)), url

    monkeypatch.setattr(srv.api_client.net, "safe_get", _immer_404)
    monkeypatch.setattr(srv.api_client, "get_client", lambda: None)

    resp = await srv.zhlaw_get_law_metadata(srv.GetLawMetadataInput(sr_number="412.100"))
    item = resp.results[0]
    assert len(calls) == srv.api_client.METADATA_MAX_ATTEMPTS
    assert item.found is False
    assert item.cached_title == "Volksschulgesetz"
    assert "HTTP 404" in item.error
    assert "Bestand" in item.error
    assert "nicht auf zh.ch gefunden" not in item.error
