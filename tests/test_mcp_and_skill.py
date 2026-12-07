"""Unit tests for the Agent Skill (SKILL.md) and the optional MCP 2.x stdio server."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from pingu_epubforge.mcp_server import create_mcp_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _extract_tool_payload(call_result: Any) -> dict[str, Any]:
    """Extract the structured JSON dictionary from an MCP 2.x CallToolResult."""
    structured = getattr(call_result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    # Fallback: parse JSON text block from content
    for block in getattr(call_result, "content", []):
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    raise AssertionError(f"Could not extract JSON dict from MCP tool result: {call_result!r}")


def test_agent_skill_frontmatter_and_sections() -> None:
    """The repository Agent Skill has valid frontmatter and covers all core commands."""
    skill_path = REPO_ROOT / ".agents" / "skills" / "pingu-epubforge" / "SKILL.md"
    assert skill_path.is_file()

    text = skill_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    _, fm_raw, body = text.split("---\n", 2)
    frontmatter = yaml.safe_load(fm_raw)

    assert frontmatter["name"] == "pingu-epubforge"
    assert isinstance(frontmatter["description"], str)
    assert len(frontmatter["description"]) > 40

    for keyword in (
        "inspect",
        "fix",
        "compress",
        "clean",
        "forge",
        "metadata",
        "pdf2epub",
        "--dry-run",
        "--toc-page",
        "--toc-title",
        "--title-page",
        "--tracking",
        "--rotate-landscape",
        "--preset",
        "pingu",
        "--clean-text-headers",
        "--clean-headers-footers",
        "--outline-depth",
        "--cover-render-page",
        "--tables",
        "epubforge://guide/workflows",
    ):
        assert keyword in body


def test_mcp_server_registers_all_tools_and_annotations() -> None:
    """MCP 2.x server exposes all 8 tools with accurate ToolAnnotations."""
    pytest.importorskip("mcp")
    server = create_mcp_server()
    tools = asyncio.run(server.list_tools())

    tools_by_name = {tool.name: tool for tool in tools}
    assert set(tools_by_name.keys()) == {
        "inspect_epub",
        "fix_epub",
        "compress_epub",
        "clean_epub",
        "forge_epub",
        "convert_pdf_to_epub",
        "get_epub_metadata",
        "update_epub_metadata",
    }

    inspect_ann = tools_by_name["inspect_epub"].annotations
    assert inspect_ann is not None
    assert inspect_ann.read_only_hint is True
    assert inspect_ann.destructive_hint is False

    fix_ann = tools_by_name["fix_epub"].annotations
    assert fix_ann is not None
    assert fix_ann.read_only_hint is False
    assert fix_ann.destructive_hint is False


def test_mcp_server_tool_invocations_end_to_end(
    valid_epub: Path,
    epub_with_kindle_issues: Path,
    epub_with_repeated_images: Path,
    synthetic_novel_pdf: Path,
    tmp_path: Path,
) -> None:
    """All 6 MCP 2.x tools execute cleanly on synthetic fixtures and return valid JSON dicts."""
    pytest.importorskip("mcp")
    server = create_mcp_server()

    async def _run_all() -> dict[str, dict[str, Any]]:
        res_inspect = await server.call_tool("inspect_epub", {"epub_path": str(valid_epub)})
        res_fix = await server.call_tool(
            "fix_epub",
            {
                "input_path": str(epub_with_kindle_issues),
                "output_path": str(tmp_path / "mcp_fixed.epub"),
                "clean_toc": True,
            },
        )
        res_compress = await server.call_tool(
            "compress_epub",
            {
                "input_path": str(valid_epub),
                "output_path": str(tmp_path / "mcp_compressed.epub"),
                "quality": 80,
            },
        )
        # Default dry_run=True preview
        res_clean_dry = await server.call_tool(
            "clean_epub",
            {"input_path": str(epub_with_repeated_images)},
        )
        res_clean = await server.call_tool(
            "clean_epub",
            {
                "input_path": str(epub_with_repeated_images),
                "output_path": str(tmp_path / "mcp_cleaned.epub"),
                "dry_run": False,
            },
        )
        res_forge = await server.call_tool(
            "forge_epub",
            {
                "input_path": str(epub_with_repeated_images),
                "output_path": str(tmp_path / "mcp_forged.epub"),
                "clean_repeated": True,
                "fix_kindle": True,
                "max_mb": 45.0,
            },
        )
        res_pdf = await server.call_tool(
            "convert_pdf_to_epub",
            {
                "input_path": str(synthetic_novel_pdf),
                "output_path": str(tmp_path / "mcp_from_pdf.epub"),
                "language": "en",
            },
        )
        res_get_meta = await server.call_tool(
            "get_epub_metadata",
            {"epub_path": str(valid_epub)},
        )
        res_upd_meta = await server.call_tool(
            "update_epub_metadata",
            {
                "input_path": str(valid_epub),
                "output_path": str(tmp_path / "mcp_meta.epub"),
                "title": "MCP Updated Title",
                "series": "MCP Series",
                "series_index": "1",
            },
        )
        return {
            "inspect": _extract_tool_payload(res_inspect),
            "fix": _extract_tool_payload(res_fix),
            "compress": _extract_tool_payload(res_compress),
            "clean_dry": _extract_tool_payload(res_clean_dry),
            "clean": _extract_tool_payload(res_clean),
            "forge": _extract_tool_payload(res_forge),
            "pdf": _extract_tool_payload(res_pdf),
            "get_meta": _extract_tool_payload(res_get_meta),
            "upd_meta": _extract_tool_payload(res_upd_meta),
        }

    results = asyncio.run(_run_all())

    assert results["inspect"]["is_valid"] is True
    assert results["fix"]["errors_before"] > 0
    assert results["fix"]["errors_after"] == 0
    assert results["compress"]["audit_after"]["is_valid"] is True
    assert results["clean_dry"]["dry_run"] is True
    assert results["clean_dry"]["output_path"] is None
    assert results["clean"]["dry_run"] is False
    assert len(results["clean"]["migrated_anchors"]) == 6
    assert results["clean"]["audit_after"]["is_valid"] is True
    assert results["forge"]["audit_after"]["is_valid"] is True
    assert results["pdf"]["chapter_count"] == 2
    assert results["pdf"]["audit_after"]["is_valid"] is True
    assert results["get_meta"]["title"] == "Sample Synthetic Book"
    assert results["upd_meta"]["metadata_after"]["title"] == "MCP Updated Title"
    assert results["upd_meta"]["metadata_after"]["series"] == "MCP Series"
    assert results["upd_meta"]["audit_after"]["is_valid"] is True


def test_mcp_server_missing_sdk_raises_actionable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing optional [mcp] extra raises an ImportError with install instructions."""
    real_import_module = importlib.import_module

    def _fake_import(name: str, package: str | None = None) -> Any:
        if name.startswith("mcp"):
            raise ModuleNotFoundError("No module named 'mcp'")
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _fake_import)

    with pytest.raises(ImportError, match=r"pingu-epubforge\[mcp\]"):
        create_mcp_server()


def test_mcp_server_exposes_workflow_resource_prompts_and_v020_schemas() -> None:
    """MCP 2.x exposes workflow guide resource, guided prompts, and synced v0.2.0 parameters."""
    pytest.importorskip("mcp")
    server = create_mcp_server()

    async def _inspect_server() -> tuple[Any, Any, Any, Any, Any]:
        tools = await server.list_tools()
        resources = await server.list_resources()
        guide = await server.read_resource("epubforge://guide/workflows")
        prompts = await server.list_prompts()
        pdf_prompt = await server.get_prompt(
            "convert_pdf_to_epub_guided", {"pdf_path": "book.pdf", "language": "es"}
        )
        return tools, resources, guide, prompts, pdf_prompt

    tools, resources, guide, prompts, pdf_prompt = asyncio.run(_inspect_server())

    tools_by_name = {tool.name: tool for tool in tools}
    pdf_props = tools_by_name["convert_pdf_to_epub"].input_schema["properties"]
    for param in (
        "toc_page",
        "toc_title",
        "title_page",
        "tracking",
        "rotate_landscape",
        "cover_render_page",
        "clean_headers_footers",
        "outline_depth",
        "tables",
    ):
        assert param in pdf_props

    for tool_name in ("fix_epub", "forge_epub"):
        props = tools_by_name[tool_name].input_schema["properties"]
        for param in ("toc_page", "toc_title", "title_page", "rotate_landscape"):
            assert param in props
    assert "preset" in tools_by_name["forge_epub"].input_schema["properties"]
    assert "clean_text_headers" in tools_by_name["forge_epub"].input_schema["properties"]
    assert "clean_text_headers" in tools_by_name["clean_epub"].input_schema["properties"]

    resource_uris = {str(res.uri) for res in resources}
    assert "epubforge://guide/workflows" in resource_uris
    guide_text = "".join(str(getattr(item, "content", item)) for item in guide)
    assert "toc_page" in guide_text
    assert "tracking" in guide_text
    assert "rotate_landscape" in guide_text
    assert "pingu" in guide_text
    assert "clean_text_headers" in guide_text
    assert "outline_depth" in guide_text
    assert "cover_render_page" in guide_text

    prompt_names = {p.name for p in prompts}
    assert {
        "prepare_epub_for_kindle",
        "convert_pdf_to_epub_guided",
        "audit_and_fix_epub",
    }.issubset(prompt_names)
    assert pdf_prompt.messages
