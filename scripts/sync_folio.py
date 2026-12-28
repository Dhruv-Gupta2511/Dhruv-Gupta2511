#!/usr/bin/env python3
"""Stdlib-only GitHub Profile Folio SVG generator driven by config/folio.json."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "folio.json"
ASSETS_DIR = ROOT / "assets"
README_PATH = ROOT / "README.md"

FOLIO_START = "<!-- FOLIO_START -->"
FOLIO_END = "<!-- FOLIO_END -->"

FONT_SERIF = "Georgia, 'Times New Roman', 'Palatino Linotype', serif"
FONT_SANS = "'Segoe UI', -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif"
FONT_MONO = "'Cascadia Code', 'JetBrains Mono', Consolas, 'Liberation Mono', Menlo, monospace"


def esc(value: object) -> str:
    return xml_escape(str(value), {'"': "&quot;"})


def trunc(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)].rstrip() + "…"


def load_config() -> dict:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def get_depth(cfg: dict) -> dict:
    d = cfg.get("depth", {})
    return {
        "iso_grid_opacity": float(d.get("iso_grid_opacity", 0.06)),
        "stack_layers": max(0, int(d.get("stack_layers", 3))),
        "sheen_duration_s": max(1.0, float(d.get("sheen_duration_s", 7))),
        "ticks_opacity": float(d.get("ticks_opacity", 0.35)),
        "parallax_drift_s": max(2.0, float(d.get("parallax_drift_s", 14))),
    }


def depth_defs(prefix: str, gold: str, ink: str, bg: str, height: int, radius: int, clip_geom: str, depth: dict) -> str:
    return f'''    <pattern id="isoGrid" width="56" height="32.33" patternUnits="userSpaceOnUse">
      <path d="M 0 16.165 L 28 0 L 56 16.165 L 28 32.33 Z" fill="none" stroke="{gold}" stroke-width="0.6" stroke-opacity="{depth['iso_grid_opacity']:.3f}"/>
      <line x1="28" y1="0" x2="28" y2="32.33" stroke="{gold}" stroke-width="0.4" stroke-opacity="{depth['iso_grid_opacity'] * 0.65:.3f}"/>
    </pattern>
    <linearGradient id="goldSheen" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="40%" stop-color="{gold}" stop-opacity="0.045"/>
      <stop offset="50%" stop-color="{ink}" stop-opacity="0.095"/>
      <stop offset="60%" stop-color="{gold}" stop-opacity="0.045"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
    <clipPath id="{prefix}-depth-clip">
      {clip_geom}
    </clipPath>'''


def stacked_under_pages(gold: str, height: int, radius: int, depth: dict, chamfer: bool = False) -> str:
    n = depth["stack_layers"]
    if n <= 0:
        return ""
    lines: list[str] = []
    for i in range(n, 0, -1):
        off = i * 3
        op = 0.18 - ((i - 1) / max(1, n - 1)) * 0.10 if n > 1 else 0.14
        if chamfer:
            pts = f"{12 + off},{12 + off} {1032 + off},{12 + off} {1088 + off},{68 + off} {1088 + off},{height - 12 + off} {12 + off},{height - 12 + off}"
            lines.append(f'  <polygon points="{pts}" fill="none" stroke="{gold}" stroke-opacity="{op:.2f}" stroke-width="0.9"/>')
        else:
            lines.append(
                f'  <rect x="{12 + off}" y="{12 + off}" width="1076" height="{height - 24}" rx="{radius}" fill="none" stroke="{gold}" stroke-opacity="{op:.2f}" stroke-width="0.9"/>'
            )
    return "\n".join(lines)


def depth_overlay(prefix: str, height: int, depth: dict) -> str:
    return f'''  <g clip-path="url(#{prefix}-depth-clip)">
    <g>
      <rect x="-56" y="-33" width="1212" height="{height + 66}" fill="url(#isoGrid)"/>
      <animateTransform attributeName="transform" type="translate" values="-28,-16;0,0;-28,-16" dur="{depth['parallax_drift_s']:g}s" repeatCount="indefinite"/>
    </g>
    <g>
      <polygon points="0,0 240,0 130,{height} -110,{height}" fill="url(#goldSheen)">
        <animateTransform attributeName="transform" type="translate" values="-360,0;1420,0" dur="{depth['sheen_duration_s']:g}s" repeatCount="indefinite"/>
      </polygon>
    </g>
  </g>'''


def registration_ticks(gold: str, height: int, depth: dict) -> str:
    op = depth["ticks_opacity"]
    y2 = height - 6
    return f'''  <g stroke="{gold}" stroke-opacity="{op:.2f}" stroke-width="0.85" fill="none">
    <path d="M 2,6 L 10,6 M 6,2 L 6,10"/>
    <path d="M 1090,6 L 1098,6 M 1094,2 L 1094,10"/>
    <path d="M 2,{y2} L 10,{y2} M 6,{y2 - 4} L 6,{y2 + 4}"/>
    <path d="M 1090,{y2} L 1098,{y2} M 1094,{y2 - 4} L 1094,{y2 + 4}"/>
  </g>'''


def seed_repo_objects(cfg: dict) -> list[dict]:
    meta_map = cfg.get("repo_meta", {})
    repos: list[dict] = []
    for name in cfg.get("seed_repos", []):
        meta = meta_map.get(name, {})
        repos.append(
            {
                "name": name,
                "language": meta.get("language") or "Code",
                "description": meta.get("description") or "",
                "forks": int(meta.get("forks") or 0),
                "url": f"https://github.com/{cfg['identity']['handle']}/{name}",
                "pushed_at": "",
            }
        )
    return repos


def fetch_github_repos(cfg: dict) -> tuple[list[dict], str]:
    handle = cfg["identity"]["handle"]
    url = f"https://api.github.com/users/{handle}/repos?per_page=100&type=owner"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{handle}-folio-sync",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, list) or not payload:
            return seed_repo_objects(cfg), "seed-fallback"

        meta_map = cfg.get("repo_meta", {})
        seed_order = {name.lower(): idx for idx, name in enumerate(cfg.get("seed_repos", []))}
        repos: list[dict] = []
        for item in payload:
            name = item.get("name", "")
            if not name or name.lower() == handle.lower():
                continue
            fallback = meta_map.get(name, {})
            repos.append(
                {
                    "name": name,
                    "language": item.get("language") or fallback.get("language") or "Code",
                    "description": item.get("description") or fallback.get("description") or "",
                    "forks": int(item.get("forks_count") or 0),
                    "url": item.get("html_url") or f"https://github.com/{handle}/{name}",
                    "pushed_at": item.get("pushed_at") or "",
                }
            )
        if not repos:
            return seed_repo_objects(cfg), "seed-fallback"

        repos.sort(
            key=lambda r: (
                0 if r["name"].lower() in seed_order else 1,
                seed_order.get(r["name"].lower(), 9999),
                r["name"].lower(),
            )
        )
        return repos, "github-api"
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, OSError):
        return seed_repo_objects(cfg), "seed-fallback"


def render_page_01_identity(cfg: dict) -> str:
    p = cfg["palette"]
    depth = get_depth(cfg)
    idn = cfg["identity"]
    bg, panel, gold, gold_dim, ink = p["bg"], p["panel"], p["gold"], p["gold_dim"], p["ink"]
    r = int(cfg["layout"].get("corner_radius", 2))
    name = esc(idn["name"])
    handle = esc(idn["handle"])
    email = esc(idn["email"])
    program = esc(idn["program"])
    height = 320
    clip_geom = '<polygon points="12,12 1032,12 1088,68 1088,308 12,308"/>'

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 {height}" width="1100" height="{height}" role="img" aria-label="{name} — Identity">
  <defs>
    <linearGradient id="p1-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{panel}"/>
      <stop offset="55%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="#08080A"/>
    </linearGradient>
    <linearGradient id="p1-gold" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{ink}"/>
      <stop offset="48%" stop-color="{gold}"/>
      <stop offset="100%" stop-color="{gold_dim}"/>
    </linearGradient>
    <linearGradient id="p1-rim" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="25%" stop-color="{gold}" stop-opacity="0.55"/>
      <stop offset="50%" stop-color="{ink}" stop-opacity="0.72"/>
      <stop offset="75%" stop-color="{gold}" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="p1-fold" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0.22"/>
      <stop offset="50%" stop-color="{panel}"/>
      <stop offset="100%" stop-color="{bg}"/>
    </linearGradient>
    <linearGradient id="p1-shimmer" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="45%" stop-color="{ink}" stop-opacity="0.3"/>
      <stop offset="55%" stop-color="#FFFFFF" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
    <radialGradient id="p1-glow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0.16"/>
      <stop offset="60%" stop-color="{gold}" stop-opacity="0.03"/>
      <stop offset="100%" stop-color="{bg}" stop-opacity="0"/>
    </radialGradient>
    <clipPath id="p1-fold-clip">
      <polygon points="1032,12 1088,68 1088,12"/>
    </clipPath>
{depth_defs("p1", gold, ink, bg, height, r, clip_geom, depth)}
  </defs>

  <rect width="1100" height="{height}" fill="{bg}"/>

{stacked_under_pages(gold, height, r, depth, chamfer=True)}

  <polygon points="12,12 1032,12 1088,68 1088,308 12,308" fill="url(#p1-bg)" stroke="{gold}" stroke-opacity="0.28" stroke-width="1"/>
{depth_overlay("p1", height, depth)}
  <rect x="24" y="24" width="1052" height="272" rx="{r}" fill="none" stroke="{gold}" stroke-opacity="0.08" stroke-width="0.8"/>
  <line x1="12" y1="12.5" x2="1032" y2="12.5" stroke="url(#p1-rim)" stroke-width="1.2"/>

  <polygon points="1032,12 1032,68 1088,68" fill="url(#p1-fold)" stroke="{gold}" stroke-opacity="0.35" stroke-width="0.9"/>
  <line x1="1032" y1="12" x2="1088" y2="68" stroke="{ink}" stroke-opacity="0.45" stroke-width="1"/>
  <g clip-path="url(#p1-fold-clip)">
    <polygon points="1010,12 1024,12 1094,82 1080,82" fill="url(#p1-shimmer)">
      <animateTransform attributeName="transform" type="translate" values="-36,0;36,0;-36,0" dur="5.5s" repeatCount="indefinite"/>
      <animate attributeName="opacity" values="0;0.9;0.9;0" keyTimes="0;0.2;0.8;1" dur="5.5s" repeatCount="indefinite"/>
    </polygon>
  </g>
  <line x1="1032" y1="12" x2="1088" y2="68" stroke="{ink}" stroke-width="1.6" opacity="0.2">
    <animate attributeName="opacity" values="0.15;0.75;0.15" dur="4.2s" repeatCount="indefinite"/>
  </line>

  <g stroke="{gold}" stroke-opacity="0.72" stroke-width="1.4" fill="none">
    <path d="M 12,38 L 12,12 L 38,12"/>
    <path d="M 12,282 L 12,308 L 38,308"/>
    <path d="M 1062,308 L 1088,308 L 1088,282"/>
  </g>
{registration_ticks(gold, height, depth)}

  <text x="58" y="54" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="10.5" letter-spacing="2.4">FOLIO 01 / 04  —  IDENTITY</text>
  <line x1="58" y1="68" x2="660" y2="68" stroke="{gold}" stroke-opacity="0.18" stroke-width="0.9"/>

  <text x="58" y="156" fill="url(#p1-gold)" font-family="{FONT_SERIF}" font-size="68" font-weight="400" letter-spacing="6">{name}</text>

  <line x1="58" y1="180" x2="540" y2="180" stroke="url(#p1-gold)" stroke-width="1" opacity="0.72"/>
  <circle cx="548" cy="180" r="2.2" fill="{gold}">
    <animate attributeName="opacity" values="0.35;1;0.35" dur="2.8s" repeatCount="indefinite"/>
  </circle>

  <text x="58" y="216" fill="{ink}" font-family="{FONT_SANS}" font-size="16.5" font-weight="300" letter-spacing="0.8">{program}</text>

  <text x="58" y="262" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="11.5" letter-spacing="1.2">
    <tspan fill="{gold}">{handle}</tspan>
    <tspan fill="#3E3B35">   /   </tspan>
    <tspan fill="{ink}" opacity="0.78">{email}</tspan>
  </text>

  <g transform="translate(895, 168)">
    <circle r="112" fill="url(#p1-glow)"/>
    <g stroke="{gold}" stroke-opacity="0.22" stroke-width="0.9">
      <line x1="-108" y1="0" x2="-74" y2="0"/>
      <line x1="74" y1="0" x2="108" y2="0"/>
      <line x1="0" y1="-108" x2="0" y2="-74"/>
      <line x1="0" y1="74" x2="0" y2="108"/>
    </g>
    <g>
      <circle r="92" fill="none" stroke="{gold}" stroke-opacity="0.28" stroke-width="1" stroke-dasharray="2 8"/>
      <circle r="80" fill="none" stroke="{gold}" stroke-opacity="0.48" stroke-width="0.9" stroke-dasharray="38 14 14 14"/>
      <line x1="0" y1="-98" x2="0" y2="-84" stroke="{ink}" stroke-width="1.6"/>
      <line x1="0" y1="84" x2="0" y2="98" stroke="{gold}" stroke-width="1.2"/>
      <line x1="84" y1="0" x2="98" y2="0" stroke="{gold}" stroke-width="1.2"/>
      <line x1="-98" y1="0" x2="-84" y2="0" stroke="{gold}" stroke-width="1.2"/>
      <polygon points="0,-102 -4,-92 4,-92" fill="{gold}"/>
      <animateTransform attributeName="transform" type="rotate" from="0" to="360" dur="36s" repeatCount="indefinite"/>
    </g>
    <g>
      <circle r="58" fill="none" stroke="{gold}" stroke-opacity="0.55" stroke-width="1" stroke-dasharray="26 10"/>
      <polygon points="0,-54 4,-46 0,-38 -4,-46" fill="{gold}" opacity="0.85"/>
      <polygon points="0,54 4,46 0,38 -4,46" fill="{gold}" opacity="0.45"/>
      <polygon points="54,0 46,4 38,0 46,-4" fill="{gold}" opacity="0.65"/>
      <polygon points="-54,0 -46,4 -38,0 -46,-4" fill="{gold}" opacity="0.65"/>
      <animateTransform attributeName="transform" type="rotate" from="360" to="0" dur="22s" repeatCount="indefinite"/>
    </g>
    <circle r="30" fill="{bg}" stroke="{gold}" stroke-opacity="0.42" stroke-width="0.9"/>
    <text x="0" y="7" text-anchor="middle" fill="url(#p1-gold)" font-family="{FONT_SERIF}" font-size="22" letter-spacing="2">DG</text>
    <circle r="30" fill="none" stroke="{gold}" stroke-width="0.9" opacity="0.1">
      <animate attributeName="r" values="30;44;30" dur="3.6s" repeatCount="indefinite"/>
      <animate attributeName="opacity" values="0.45;0;0.45" dur="3.6s" repeatCount="indefinite"/>
    </circle>
    <g fill="{gold_dim}" font-family="{FONT_MONO}" font-size="9" letter-spacing="1.4" text-anchor="middle">
      <text x="0" y="-114">N</text>
      <text x="0" y="122">S</text>
      <text x="118" y="3">E</text>
      <text x="-118" y="3">W</text>
    </g>
  </g>
</svg>
'''


def render_page_02_arsenal(cfg: dict) -> str:
    p = cfg["palette"]
    depth = get_depth(cfg)
    bg, panel, gold, gold_dim, ink = p["bg"], p["panel"], p["gold"], p["gold_dim"], p["ink"]
    r = int(cfg["layout"].get("corner_radius", 2))
    stagger = int(cfg["layout"].get("anim_stagger_ms", 140)) / 1000.0
    items = cfg.get("arsenal", [])
    rows = max(1, math.ceil(len(items) / 2))
    row_step = 32
    height = 128 + rows * row_step
    track_w = 292
    frame_h = height - 24
    inner_h = height - 48
    div_bottom = height - 44
    clip_geom = f'<rect x="12" y="12" width="1076" height="{frame_h}" rx="{r}"/>'

    bars_svg: list[str] = []
    for idx, item in enumerate(items):
        col = 0 if idx < rows else 1
        row = idx if idx < rows else idx - rows
        x = 58 if col == 0 else 586
        y = 102 + row * row_step
        label = esc(trunc(str(item.get("name", "")), 16))
        lvl = max(10, min(100, int(item.get("level", 75))))
        fill_w = round(track_w * (lvl / 100.0), 1)
        begin = f"{idx * stagger:.2f}s"
        bars_svg.append(
            f'''    <g transform="translate({x}, {y})">
      <circle cx="0" cy="-4" r="2.8" fill="{gold}">
        <animate attributeName="opacity" values="0.35;1;0.35" begin="{begin}" dur="3.2s" repeatCount="indefinite"/>
      </circle>
      <text x="16" y="0" fill="{ink}" letter-spacing="0.5">{label}</text>
      <rect x="164" y="-7.5" width="{track_w}" height="6" rx="{r}" fill="#18181D"/>
      <rect x="164" y="-7.5" width="{fill_w}" height="6" rx="{r}" fill="url(#p2-gold)">
        <animate attributeName="opacity" values="0.65;1;0.65" begin="{begin}" dur="3.2s" repeatCount="indefinite"/>
      </rect>
    </g>'''
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 {height}" width="1100" height="{height}" role="img" aria-label="Technical Arsenal">
  <defs>
    <linearGradient id="p2-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{panel}"/>
      <stop offset="55%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="#08080A"/>
    </linearGradient>
    <linearGradient id="p2-gold" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold_dim}"/>
      <stop offset="65%" stop-color="{gold}"/>
      <stop offset="100%" stop-color="{ink}"/>
    </linearGradient>
    <linearGradient id="p2-rim" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="25%" stop-color="{gold}" stop-opacity="0.5"/>
      <stop offset="50%" stop-color="{ink}" stop-opacity="0.65"/>
      <stop offset="75%" stop-color="{gold}" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
{depth_defs("p2", gold, ink, bg, height, r, clip_geom, depth)}
  </defs>

  <rect width="1100" height="{height}" fill="{bg}"/>

{stacked_under_pages(gold, height, r, depth)}

  <rect x="12" y="12" width="1076" height="{frame_h}" rx="{r}" fill="url(#p2-bg)" stroke="{gold}" stroke-opacity="0.28" stroke-width="1"/>
{depth_overlay("p2", height, depth)}
  <rect x="24" y="24" width="1052" height="{inner_h}" rx="{r}" fill="none" stroke="{gold}" stroke-opacity="0.08" stroke-width="0.8"/>
  <line x1="12" y1="12.5" x2="1088" y2="12.5" stroke="url(#p2-rim)" stroke-width="1.2"/>

  <g stroke="{gold}" stroke-opacity="0.72" stroke-width="1.4" fill="none">
    <path d="M 12,36 L 12,12 L 36,12"/>
    <path d="M 1064,12 L 1088,12 L 1088,36"/>
    <path d="M 12,{height - 36} L 12,{height - 12} L 36,{height - 12}"/>
    <path d="M 1064,{height - 12} L 1088,{height - 12} L 1088,{height - 36}"/>
  </g>
{registration_ticks(gold, height, depth)}

  <text x="58" y="54" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="10.5" letter-spacing="2.4">FOLIO 02 / 04  —  TECHNICAL ARSENAL</text>
  <text x="1042" y="54" text-anchor="end" fill="{gold_dim}" opacity="0.8" font-family="{FONT_MONO}" font-size="10" letter-spacing="1.6">{len(items)} CORE TECHNOLOGIES</text>
  <line x1="58" y1="68" x2="1042" y2="68" stroke="{gold}" stroke-opacity="0.18" stroke-width="0.9"/>

  <line x1="550" y1="88" x2="550" y2="{div_bottom}" stroke="{gold}" stroke-opacity="0.12" stroke-width="0.8"/>

  <g font-family="{FONT_MONO}" font-size="12.5">
{chr(10).join(bars_svg)}
  </g>
</svg>
'''


def render_page_03_projects(cfg: dict, repos: list[dict]) -> str:
    p = cfg["palette"]
    depth = get_depth(cfg)
    lay = cfg["layout"]
    bg, panel, gold, gold_dim, ink = p["bg"], p["panel"], p["gold"], p["gold_dim"], p["ink"]
    columns = max(1, int(lay.get("columns", 3)))
    gap = int(lay.get("card_gap", 18))
    radius = int(lay.get("corner_radius", 2))
    show_forks = bool(lay.get("show_forks", True))
    stagger = int(lay.get("anim_stagger_ms", 140)) / 1000.0
    accent_mode = str(lay.get("accent_mode", "gold-pulse"))

    pad_x = 58
    grid_w = 1100 - (pad_x * 2)
    card_w = (grid_w - gap * (columns - 1)) / columns
    card_h = 108
    rows = max(1, math.ceil(len(repos) / columns))
    top_y = 92
    bottom_pad = 38
    height = int(top_y + rows * card_h + (rows - 1) * gap + bottom_pad)
    frame_h = height - 24
    inner_h = height - 48
    clip_geom = f'<rect x="12" y="12" width="1076" height="{frame_h}" rx="{radius}"/>'

    cards_svg: list[str] = []
    for idx, repo in enumerate(repos):
        r_idx = idx // columns
        c_idx = idx % columns
        x = pad_x + c_idx * (card_w + gap)
        y = top_y + r_idx * (card_h + gap)
        begin = f"{idx * stagger:.2f}s"

        name = esc(trunc(repo["name"], 20))
        lang = repo.get("language") or "Code"
        desc = repo.get("description") or ""
        forks = int(repo.get("forks") or 0)

        meta_parts = [lang]
        if desc:
            meta_parts.append(trunc(desc, 22))
        if show_forks and forks > 0:
            meta_parts.append(f"{forks} forks" if forks != 1 else "1 fork")
        meta_line = esc(" · ".join(meta_parts))

        dot_x = card_w - 22
        if accent_mode == "gold-pulse":
            dot_markup = (
                f'    <circle cx="{dot_x:.1f}" cy="22" r="3.4" fill="{gold}">\n'
                f'      <animate attributeName="opacity" values="0.25;1;0.25" begin="{begin}" dur="2.8s" repeatCount="indefinite"/>\n'
                f'    </circle>\n'
                f'    <circle cx="{dot_x:.1f}" cy="22" r="3.4" fill="none" stroke="{gold}" stroke-width="0.9">\n'
                f'      <animate attributeName="r" values="3.4;9.5" begin="{begin}" dur="2.8s" repeatCount="indefinite"/>\n'
                f'      <animate attributeName="opacity" values="0.7;0" begin="{begin}" dur="2.8s" repeatCount="indefinite"/>\n'
                f'    </circle>'
            )
        elif accent_mode == "breathe":
            dot_markup = (
                f'    <circle cx="{dot_x:.1f}" cy="22" r="3.4" fill="{gold}">\n'
                f'      <animate attributeName="opacity" values="0.3;0.95;0.3" begin="{begin}" dur="3.6s" repeatCount="indefinite"/>\n'
                f'    </circle>'
            )
        else:
            dot_markup = f'    <circle cx="{dot_x:.1f}" cy="22" r="3.4" fill="{gold}"/>'

        cards_svg.append(
            f'''  <g transform="translate({x:.1f}, {y:.1f})">
    <rect width="{card_w:.1f}" height="{card_h}" rx="{radius}" fill="url(#p3-card)" stroke="{gold}" stroke-opacity="0.24" stroke-width="0.9"/>
    <line x1="0" y1="0" x2="52" y2="0" stroke="{gold}" stroke-width="1.6"/>
{dot_markup}
    <text x="20" y="25" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="9.5" letter-spacing="1.5">{idx + 1:02d}</text>
    <text x="20" y="57" fill="{ink}" font-family="{FONT_SERIF}" font-size="20.5" letter-spacing="0.4">{name}</text>
    <text x="20" y="85" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="10.4">{meta_line}</text>
  </g>'''
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 {height}" width="1100" height="{height}" role="img" aria-label="Selected Projects">
  <defs>
    <linearGradient id="p3-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{panel}"/>
      <stop offset="55%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="#08080A"/>
    </linearGradient>
    <linearGradient id="p3-card" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{panel}"/>
      <stop offset="100%" stop-color="{bg}"/>
    </linearGradient>
    <linearGradient id="p3-rim" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="25%" stop-color="{gold}" stop-opacity="0.5"/>
      <stop offset="50%" stop-color="{ink}" stop-opacity="0.65"/>
      <stop offset="75%" stop-color="{gold}" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
{depth_defs("p3", gold, ink, bg, height, radius, clip_geom, depth)}
  </defs>

  <rect width="1100" height="{height}" fill="{bg}"/>

{stacked_under_pages(gold, height, radius, depth)}

  <rect x="12" y="12" width="1076" height="{frame_h}" rx="{radius}" fill="url(#p3-bg)" stroke="{gold}" stroke-opacity="0.28" stroke-width="1"/>
{depth_overlay("p3", height, depth)}
  <rect x="24" y="24" width="1052" height="{inner_h}" rx="{radius}" fill="none" stroke="{gold}" stroke-opacity="0.08" stroke-width="0.8"/>
  <line x1="12" y1="12.5" x2="1088" y2="12.5" stroke="url(#p3-rim)" stroke-width="1.2"/>

  <g stroke="{gold}" stroke-opacity="0.72" stroke-width="1.4" fill="none">
    <path d="M 12,36 L 12,12 L 36,12"/>
    <path d="M 1064,12 L 1088,12 L 1088,36"/>
    <path d="M 12,{height - 36} L 12,{height - 12} L 36,{height - 12}"/>
    <path d="M 1064,{height - 12} L 1088,{height - 12} L 1088,{height - 36}"/>
  </g>
{registration_ticks(gold, height, depth)}

  <text x="58" y="54" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="10.5" letter-spacing="2.4">FOLIO 03 / 04  —  PROJECTS</text>
  <text x="1042" y="54" text-anchor="end" fill="{gold_dim}" opacity="0.85" font-family="{FONT_MONO}" font-size="10" letter-spacing="1.6">{columns} × {rows} INDEX  ·  {len(repos)} REPOS</text>
  <line x1="58" y1="68" x2="1042" y2="68" stroke="{gold}" stroke-opacity="0.18" stroke-width="0.9"/>

{chr(10).join(cards_svg)}
</svg>
'''


def render_page_04_archive(cfg: dict, repos: list[dict]) -> str:
    p = cfg["palette"]
    depth = get_depth(cfg)
    idn = cfg["identity"]
    bg, panel, gold, gold_dim, ink = p["bg"], p["panel"], p["gold"], p["gold_dim"], p["ink"]
    radius = int(cfg["layout"].get("corner_radius", 2))
    show_forks = bool(cfg["layout"].get("show_forks", True))
    handle = esc(idn["handle"])

    row_step = 21
    start_y = 116
    last_y = start_y + max(0, len(repos) - 1) * row_step
    prompt_line_y = last_y + 20
    prompt_text_y = prompt_line_y + 20
    height = prompt_text_y + 28
    frame_h = height - 24
    inner_h = height - 48
    clip_geom = f'<rect x="12" y="12" width="1076" height="{frame_h}" rx="{radius}"/>'

    rows_svg: list[str] = []
    for idx, repo in enumerate(repos):
        ry = start_y + idx * row_step
        name_raw = trunc(repo["name"], 28)
        name = esc(name_raw)
        lang = repo.get("language") or "Code"
        forks = int(repo.get("forks") or 0)
        suffix = ""
        if show_forks and forks > 0:
            suffix = f" · {forks} forks" if forks != 1 else " · 1 fork"
        meta_raw = f"{lang}{suffix}"
        meta = esc(meta_raw)
        leader_start = 104 + len(name_raw) * 7.4
        leader_end = max(leader_start + 12, 1028 - len(meta_raw) * 6.9)
        rows_svg.append(
            f'''    <line x1="64" y1="{ry}" x2="86" y2="{ry}" stroke="{gold}" stroke-opacity="0.38" stroke-width="1"/>
    <text x="96" y="{ry + 4}" fill="{ink}">{name}</text>
    <line x1="{leader_start:.1f}" y1="{ry}" x2="{leader_end:.1f}" y2="{ry}" stroke="{gold}" stroke-opacity="0.11" stroke-dasharray="2 5"/>
    <text x="1042" y="{ry + 4}" text-anchor="end" fill="{gold if forks > 0 else gold_dim}">{meta}</text>'''
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 {height}" width="1100" height="{height}" role="img" aria-label="Repository Archive">
  <defs>
    <linearGradient id="p4-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{panel}"/>
      <stop offset="55%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="#08080A"/>
    </linearGradient>
    <linearGradient id="p4-rim" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{gold}" stop-opacity="0"/>
      <stop offset="25%" stop-color="{gold}" stop-opacity="0.5"/>
      <stop offset="50%" stop-color="{ink}" stop-opacity="0.65"/>
      <stop offset="75%" stop-color="{gold}" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{gold}" stop-opacity="0"/>
    </linearGradient>
{depth_defs("p4", gold, ink, bg, height, radius, clip_geom, depth)}
  </defs>

  <rect width="1100" height="{height}" fill="{bg}"/>

{stacked_under_pages(gold, height, radius, depth)}

  <rect x="12" y="12" width="1076" height="{frame_h}" rx="{radius}" fill="url(#p4-bg)" stroke="{gold}" stroke-opacity="0.28" stroke-width="1"/>
{depth_overlay("p4", height, depth)}
  <rect x="24" y="24" width="1052" height="{inner_h}" rx="{radius}" fill="none" stroke="{gold}" stroke-opacity="0.08" stroke-width="0.8"/>
  <line x1="12" y1="12.5" x2="1088" y2="12.5" stroke="url(#p4-rim)" stroke-width="1.2"/>

  <g stroke="{gold}" stroke-opacity="0.72" stroke-width="1.4" fill="none">
    <path d="M 12,36 L 12,12 L 36,12"/>
    <path d="M 1064,12 L 1088,12 L 1088,36"/>
    <path d="M 12,{height - 36} L 12,{height - 12} L 36,{height - 12}"/>
    <path d="M 1064,{height - 12} L 1088,{height - 12} L 1088,{height - 36}"/>
  </g>
{registration_ticks(gold, height, depth)}

  <text x="58" y="54" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="10.5" letter-spacing="2.4">FOLIO 04 / 04  —  ARCHIVE</text>
  <text x="1042" y="54" text-anchor="end" fill="{gold_dim}" opacity="0.85" font-family="{FONT_MONO}" font-size="10" letter-spacing="1.6">{len(repos)} PUBLIC REPOSITORIES</text>
  <line x1="58" y1="68" x2="1042" y2="68" stroke="{gold}" stroke-opacity="0.18" stroke-width="0.9"/>

  <text x="58" y="96" fill="{gold}" font-family="{FONT_MONO}" font-size="13" font-weight="700" letter-spacing="0.4">github.com/{handle}/</text>
  <line x1="64" y1="106" x2="64" y2="{last_y}" stroke="{gold}" stroke-opacity="0.38" stroke-width="1"/>

  <g font-family="{FONT_MONO}" font-size="11.6">
{chr(10).join(rows_svg)}
  </g>

  <line x1="58" y1="{prompt_line_y}" x2="1042" y2="{prompt_line_y}" stroke="{gold}" stroke-opacity="0.12" stroke-width="0.8"/>
  <text x="58" y="{prompt_text_y}" font-family="{FONT_MONO}" font-size="11.2" letter-spacing="0.4">
    <tspan fill="{gold}">dhruv@folio</tspan><tspan fill="#5E584D">:~$ </tspan><tspan fill="{ink}" opacity="0.8">EOF</tspan>
  </text>
  <rect x="196" y="{prompt_text_y - 11}" width="7.5" height="12.5" fill="{gold}">
    <animate attributeName="opacity" values="1;1;0;0;1" keyTimes="0;0.45;0.5;0.95;1" dur="1.1s" repeatCount="indefinite"/>
  </rect>
  <text x="1042" y="{prompt_text_y}" text-anchor="end" fill="{gold_dim}" font-family="{FONT_MONO}" font-size="9.5" letter-spacing="1.4">STATUS: ONLINE</text>
</svg>
'''


def update_readme(cfg: dict) -> None:
    handle = cfg["identity"]["handle"]
    email = cfg["identity"]["email"]
    gold = cfg["palette"]["gold"].lstrip("#")
    bg = cfg["palette"]["bg"].lstrip("#")
    email_enc = email.replace("@", "%40").upper()
    handle_badge = handle.upper().replace("-", "--")

    folio_block = f"""{FOLIO_START}
<div align="center">

<picture><img src="./assets/page-01-identity.svg" width="100%" alt="{esc(cfg['identity']['name'])} — Identity" /></picture>

<br />

<picture><img src="./assets/page-02-arsenal.svg" width="100%" alt="Technical Arsenal" /></picture>

<br />

<picture><img src="./assets/page-03-projects.svg" width="100%" alt="Projects Folio" /></picture>

<br />

<picture><img src="./assets/page-04-archive.svg" width="100%" alt="Repository Archive" /></picture>

<br /><br />

<a href="https://github.com/{handle}"><img src="https://img.shields.io/badge/GITHUB-{handle_badge}-{gold}?style=for-the-badge&labelColor={bg}&logo=github&logoColor={gold}" alt="GitHub Profile" /></a>&nbsp;&nbsp;<a href="mailto:{email}"><img src="https://img.shields.io/badge/EMAIL-{email_enc}-{gold}?style=for-the-badge&labelColor={bg}&logo=gmail&logoColor={gold}" alt="Email" /></a>

</div>
{FOLIO_END}"""

    manual_note = (
        "\n<!-- Instant manual sync after creating a new repo:\n"
        f"curl -X POST -H \"Accept: application/vnd.github+json\" -H \"Authorization: Bearer $GITHUB_TOKEN\" "
        f"https://api.github.com/repos/{handle}/{handle}/dispatches -d '{{\"event_type\":\"sync-folio\"}}'\n"
        "-->\n"
    )

    if README_PATH.exists():
        current = README_PATH.read_text(encoding="utf-8")
        pattern = re.compile(
            re.escape(FOLIO_START) + r".*?" + re.escape(FOLIO_END),
            flags=re.DOTALL,
        )
        if pattern.search(current):
            updated = pattern.sub(lambda _: folio_block, current, count=1)
        else:
            updated = folio_block + manual_note
    else:
        updated = folio_block + manual_note

    if "repository_dispatch" not in updated and "dispatches" not in updated:
        updated = updated.rstrip() + "\n" + manual_note

    README_PATH.write_text(updated, encoding="utf-8")


def main() -> int:
    cfg = load_config()
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    repos, source = fetch_github_repos(cfg)

    outputs = {
        ASSETS_DIR / "page-01-identity.svg": render_page_01_identity(cfg),
        ASSETS_DIR / "page-02-arsenal.svg": render_page_02_arsenal(cfg),
        ASSETS_DIR / "page-03-projects.svg": render_page_03_projects(cfg, repos),
        ASSETS_DIR / "page-04-archive.svg": render_page_04_archive(cfg, repos),
    }

    for path, content in outputs.items():
        ET.fromstring(content)
        path.write_text(content, encoding="utf-8")

    shutil.copyfile(ASSETS_DIR / "page-03-projects.svg", ASSETS_DIR / "folio-projects.svg")
    update_readme(cfg)

    print(f"Synced {len(repos)} repos (source={source}) -> {len(outputs) + 1} SVGs + README.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
