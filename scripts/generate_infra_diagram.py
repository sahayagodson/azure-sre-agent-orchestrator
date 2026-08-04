"""Build docs/azure-infrastructure-diagram.svg from the icons under docs/icons.

Inlines each icon as an SVG <symbol> so the resulting diagram renders anywhere,
including github.com, without external image references.
"""

from __future__ import annotations

import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ICONS_DIR = REPO_ROOT / "docs" / "icons"
OUT_PATH = REPO_ROOT / "docs" / "azure-infrastructure-diagram.svg"

ICONS = [
    "bot-services",
    "container-app",
    "container-apps-environment",
    "sre-agent",
    "teams-connector",
    "managed-identity",
    "container-registry",
    "redis",
    "log-analytics",
    "application-insights",
    "monitor",
]


def load_icon(name: str) -> tuple[str, str]:
    """Return (viewBox, inner_content) for an icon SVG file."""
    text = (ICONS_DIR / f"{name}.svg").read_text(encoding="utf-8")
    text = re.sub(r"<\?xml[^?]*\?>", "", text)
    viewbox_match = re.search(r'viewBox="([^"]+)"', text)
    viewbox = viewbox_match.group(1) if viewbox_match else "0 0 18 18"
    text = re.sub(r"<svg[^>]*>", "", text, count=1)
    text = re.sub(r"</svg>\s*$", "", text)
    return viewbox, text.strip()


def use(icon: str, x: float, y: float, size: float) -> str:
    return (
        f'<use href="#ic-{icon}" x="{x:g}" y="{y:g}" '
        f'width="{size:g}" height="{size:g}" />'
    )


def label(x: float, y: float, text: str, cls: str = "icon-label") -> str:
    return f'<text class="{cls}" x="{x:g}" y="{y:g}">{text}</text>'


def build_svg() -> str:
    symbols = "\n    ".join(
        f'<symbol id="ic-{name}" viewBox="{vb}">{content}</symbol>'
        for name, (vb, content) in ((name, load_icon(name)) for name in ICONS)
    )

    parts: list[str] = []
    parts.append(
        '<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="900" '
        'viewBox="0 0 1400 900" role="img" aria-labelledby="title desc">'
    )
    parts.append('  <title id="title">Azure SRE Agent Orchestrator Infrastructure</title>')
    parts.append(
        '  <desc id="desc">Reference-style Azure architecture diagram with '
        "official Azure Architecture Center icons for Microsoft Teams, Azure Bot "
        "Service, Container Apps proxy, Azure SRE Agent, connector, managed "
        "identity, container registry, Redis, and observability services.</desc>"
    )
    parts.append("  <defs>")
    parts.append("    <style>")
    parts.append(
        "      .page{fill:#ffffff}"
        ".head{fill:#111827;font:700 26px 'Segoe UI',Arial,sans-serif}"
        ".sub{fill:#4b5563;font:14px 'Segoe UI',Arial,sans-serif}"
        ".azure-box{fill:none;stroke:#3a7fd5;stroke-width:2;stroke-dasharray:8 6;rx:6}"
        ".azure-label{fill:#3a7fd5;font:700 20px 'Segoe UI',Arial,sans-serif}"
        ".ext-box{fill:none;stroke:#7d8794;stroke-width:1.6;stroke-dasharray:6 5;rx:6}"
        ".ext-title{fill:#6b7280;font:13px 'Segoe UI',Arial,sans-serif}"
        ".zone{fill:none;stroke:#a5b1c2;stroke-width:1.4;stroke-dasharray:6 5;rx:6}"
        ".zone-title{fill:#4b5563;font:13px 'Segoe UI',Arial,sans-serif}"
        ".icon-label{fill:#111827;font:13px 'Segoe UI',Arial,sans-serif;text-anchor:middle}"
        ".icon-sub{fill:#6b7280;font:11.5px 'Segoe UI',Arial,sans-serif;text-anchor:middle}"
        ".flow{fill:none;stroke:#1f2937;stroke-width:2.4}"
        ".binding{fill:none;stroke:#5a6b8a;stroke-width:1.8;stroke-dasharray:7 5}"
        ".binding-label{fill:#4b5563;font:12px 'Segoe UI',Arial,sans-serif;text-anchor:middle}"
        ".step-circle{fill:#178a4a;stroke:#ffffff;stroke-width:1.4}"
        ".step-text{fill:#ffffff;font:700 13px 'Segoe UI',Arial,sans-serif;text-anchor:middle}"
        ".foot{fill:#6b7280;font:12px 'Segoe UI',Arial,sans-serif}"
    )
    parts.append("    </style>")
    parts.append(
        '    <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="9" markerHeight="9" orient="auto-start-reverse">'
        '<path d="M0 0 L10 5 L0 10z" fill="#1f2937" /></marker>'
    )
    parts.append(
        '    <marker id="arrow-binding" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
        '<path d="M0 0 L10 5 L0 10z" fill="#5a6b8a" /></marker>'
    )
    parts.append(f"    {symbols}")
    parts.append("  </defs>")

    parts.append('  <rect class="page" width="1400" height="900" />')
    parts.append(
        '  <text class="head" x="50" y="52">Azure SRE Agent Orchestrator Infrastructure</text>'
    )
    parts.append('  <rect class="azure-box" x="230" y="110" width="1140" height="740" />')
    parts.append(
        '  <g transform="translate(250,128)">'
        '<polygon points="0,26 13,0 26,26" fill="#0078d4" />'
        '<polygon points="7,26 13,14 19,26" fill="#ffffff" /></g>'
    )
    parts.append('  <text class="azure-label" x="286" y="150">Azure</text>')

    parts.append('  <rect class="ext-box" x="60" y="220" width="140" height="200" />')
    parts.append('  <text class="ext-title" x="72" y="240">External</text>')
    parts.append('  <circle cx="130" cy="300" r="30" fill="#6264a7" />')
    parts.append(
        '  <text x="130" y="310" fill="#ffffff" font-family="Segoe UI,Arial,sans-serif" '
        'font-size="28" font-weight="700" text-anchor="middle">T</text>'
    )
    parts.append(label(130, 370, "Microsoft Teams"))
    parts.append(label(130, 388, "Users", "icon-sub"))

    parts.append('  <rect class="zone" x="260" y="180" width="200" height="520" />')
    parts.append('  <text class="zone-title" x="274" y="200">Entry</text>')
    parts.append("  " + use("bot-services", 325, 265, 70))
    parts.append(label(360, 355, "Azure Bot Service"))
    parts.append('  <rect x="325" y="440" width="70" height="70" rx="8" fill="#6264a7" />')
    parts.append(
        '  <text x="360" y="488" fill="#ffffff" font-family="Segoe UI,Arial,sans-serif" '
        'font-size="28" font-weight="700" text-anchor="middle">T</text>'
    )
    parts.append(label(360, 530, "Teams Channel"))

    parts.append('  <rect class="zone" x="490" y="180" width="240" height="520" />')
    parts.append('  <text class="zone-title" x="504" y="200">Proxy</text>')
    parts.append("  " + use("container-app", 575, 265, 70))
    parts.append(label(610, 355, "Container App"))
    parts.append("  " + use("container-apps-environment", 575, 440, 70))
    parts.append(label(610, 530, "Container Apps Env"))

    parts.append('  <rect class="zone" x="760" y="180" width="240" height="520" />')
    parts.append('  <text class="zone-title" x="774" y="200">Agent</text>')
    parts.append("  " + use("sre-agent", 845, 265, 70))
    parts.append(label(880, 355, "Azure SRE Agent"))
    parts.append("  " + use("teams-connector", 845, 440, 70))
    parts.append(label(880, 530, "Teams Connector"))

    parts.append('  <rect class="zone" x="1030" y="180" width="290" height="520" />')
    parts.append('  <text class="zone-title" x="1044" y="200">Support</text>')
    parts.append("  " + use("managed-identity", 1145, 230, 60))
    parts.append(label(1175, 310, "Managed Identity"))
    parts.append("  " + use("container-registry", 1145, 370, 60))
    parts.append(label(1175, 450, "Container Registry"))
    parts.append("  " + use("redis", 1145, 510, 60))
    parts.append(label(1175, 590, "Managed Redis"))

    parts.append('  <rect class="zone" x="260" y="730" width="1060" height="110" />')
    parts.append('  <text class="zone-title" x="274" y="750">Monitor and govern</text>')
    parts.append("  " + use("log-analytics", 420, 760, 48))
    parts.append(label(444, 826, "Log Analytics"))
    parts.append("  " + use("application-insights", 680, 760, 48))
    parts.append(label(704, 826, "Application Insights"))
    parts.append("  " + use("monitor", 940, 760, 48))
    parts.append(label(964, 826, "Azure Monitor"))

    parts.append('  <path class="flow" d="M200 300 H325" marker-end="url(#arrow)" />')
    parts.append(
        '  <g transform="translate(255,300)"><circle class="step-circle" r="12" />'
        '<text class="step-text" y="4">1</text></g>'
    )
    parts.append('  <path class="flow" d="M395 300 H575" marker-end="url(#arrow)" />')
    parts.append(
        '  <g transform="translate(485,300)"><circle class="step-circle" r="12" />'
        '<text class="step-text" y="4">2</text></g>'
    )
    parts.append('  <path class="flow" d="M645 300 H845" marker-end="url(#arrow)" />')
    parts.append(
        '  <g transform="translate(745,300)"><circle class="step-circle" r="12" />'
        '<text class="step-text" y="4">3</text></g>'
    )
    parts.append(
        '  <path class="binding" d="M845 475 C 620 475 620 335 395 335" '
        'marker-end="url(#arrow-binding)" />'
    )
    parts.append(
        '  <text class="binding-label" x="620" y="388">response via connector</text>'
    )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def main() -> None:
    OUT_PATH.write_text(build_svg(), encoding="utf-8")
    print(f"wrote {OUT_PATH.relative_to(REPO_ROOT)} ({OUT_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
