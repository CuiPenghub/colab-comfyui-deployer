"""扫描 ComfyUI 官方内置模板 JSON，提取模型精确路径/文件名/URL 并对照本地与 Drive 状态。"""

import argparse
import glob
import json
import os
import shutil
import site
import sys

LOCAL_MODELS = os.environ.get("LOCAL_MODELS", "/content/ComfyUI/models")
DRIVE_MODELS = os.environ.get("DRIVE_MODELS", "/content/drive/MyDrive/ComfyUI_Storage/models")


def find_template_files(keywords, exact_names):
    """查找 Python site-packages / user site / sys.path 及 ComfyUI 目录内匹配的官方模板 JSON。"""
    candidates = []
    raw_roots = []
    try:
        raw_roots.extend(site.getsitepackages())
    except Exception:
        pass
    try:
        user_sp = site.getusersitepackages()
        if user_sp:
            raw_roots.append(user_sp)
    except Exception:
        pass
    raw_roots.extend(p for p in sys.path if p)
    raw_roots.append(os.environ.get("COMFY_WORKFLOWS_DIR", "/content/ComfyUI/user/default/workflows"))

    seen_roots = set()
    for sp in raw_roots:
        norm = os.path.abspath(sp)
        if norm in seen_roots or not os.path.isdir(norm):
            continue
        seen_roots.add(norm)
        for p in glob.glob(os.path.join(norm, "comfyui_workflow_templates*")):
            for jp in glob.glob(os.path.join(p, "**", "*.json"), recursive=True):
                candidates.append(jp)
        if norm.endswith("/workflows") or norm.endswith("\\workflows") or norm == os.path.abspath(
            os.environ.get("COMFY_WORKFLOWS_DIR", "/content/ComfyUI/user/default/workflows")
        ):
            for jp in glob.glob(os.path.join(norm, "**", "*.json"), recursive=True):
                candidates.append(jp)

    exact_set = set()
    for name in exact_names:
        norm_name = os.path.basename(name).lower()
        exact_set.add(norm_name)
        if norm_name.endswith(".json"):
            exact_set.add(norm_name[:-5])

    matched = []
    for jp in sorted(set(candidates)):
        bn = os.path.basename(jp).lower()
        stem = bn[:-5] if bn.endswith(".json") else bn
        if exact_set:
            if bn in exact_set or stem in exact_set:
                matched.append(jp)
        elif not keywords or any(k in bn for k in keywords):
            matched.append(jp)
    return matched


def extract_models_from_template(data):
    """递归提取工作流 JSON 中节点 properties.models 声明。"""
    models = []

    def walk(obj):
        if isinstance(obj, dict):
            props = obj.get("properties")
            if isinstance(props, dict) and isinstance(props.get("models"), list):
                for m in props["models"]:
                    if isinstance(m, dict) and m.get("directory") and m.get("name"):
                        models.append((m["directory"], m["name"], m.get("url", "")))
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(data)
    return models


def main():
    parser = argparse.ArgumentParser(description="Audit ComfyUI official workflow templates.")
    parser.add_argument(
        "--keywords",
        default=os.environ.get("TEMPLATE_KEYWORDS", ""),
        help="Comma-separated filename keywords to browse templates, e.g. z_image,krea,moss",
    )
    parser.add_argument(
        "--exact",
        default=os.environ.get("TEMPLATE_EXACT", ""),
        help="Comma-separated exact template filenames/stems to lock ONLY target templates, e.g. image_z_image_turbo.json",
    )
    parser.add_argument(
        "--manifest-out",
        default=os.environ.get("MANIFEST_OUT", "/tmp/official_models_manifest.json"),
        help="Path to write unique missing-from-local models manifest JSON",
    )
    args, _ = parser.parse_known_args()

    keywords = [k.strip().lower() for k in args.keywords.split(",") if k.strip()]
    exact_names = [e.strip() for e in args.exact.split(",") if e.strip()]
    template_files = find_template_files(keywords, exact_names)
    if not template_files:
        print("No matching official templates found for:", exact_names or keywords or ["ALL"])
        return

    matched_with_models = []
    missing_local = {}
    for jp in template_files:
        try:
            data = json.load(open(jp, encoding="utf-8"))
        except Exception:
            continue
        models = extract_models_from_template(data)
        if not models:
            continue
        tpl_name = os.path.basename(jp)
        matched_with_models.append(tpl_name)
        print(f"\n[TEMPLATE] {tpl_name}")
        seen_in_tpl = set()
        for d, n, u in models:
            rel = f"{d}/{n}"
            if rel in seen_in_tpl:
                continue
            seen_in_tpl.add(rel)
            local_p = os.path.join(LOCAL_MODELS, rel)
            drive_p = os.path.join(DRIVE_MODELS, rel)
            if os.path.isfile(local_p):
                tag = f"LOCAL {os.path.getsize(local_p)/1e9:.2f}GB"
            elif os.path.isfile(drive_p):
                tag = f"DRIVE {os.path.getsize(drive_p)/1e9:.2f}GB"
                missing_local.setdefault(rel, u)
            else:
                tag = "MISSING"
                missing_local.setdefault(rel, u)
            print(f"  [{tag:14s}] {rel}  <-- {u}")

    manifest = [{"rel": rel, "url": url} for rel, url in sorted(missing_local.items()) if url]
    with open(args.manifest_out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(f"\nUnique models not yet on local SSD ({len(manifest)}), manifest written to {args.manifest_out}:")
    for item in manifest:
        print(f"  {item['rel']} -> {item['url']}")
    if not exact_names and len(matched_with_models) > 1:
        print(
            f"[TIP] Matched {len(matched_with_models)} templates. "
            f"To pull ONLY your target template, re-run with TEMPLATE_EXACT=<template.json>"
        )
    du = shutil.disk_usage("/")
    print(f"[DISK] / free: {du.free/1e9:.1f} GB ({du.free/1024**3:.1f} GiB) / total: {du.total/1e9:.1f} GB")


if __name__ == "__main__":
    main()
