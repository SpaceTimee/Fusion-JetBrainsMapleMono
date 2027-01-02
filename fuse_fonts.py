#!/usr/bin/env python3

import argparse
from contextlib import ExitStack
from copy import copy, deepcopy

from fontTools import merge, subset
from fontTools.otlLib.maxContextCalc import maxCtxFont
from fontTools.ttLib import TTFont

CJK_FEATURES = ("ccmp", "cpct", "locl", "cv95")


def seed_gsub_scripts(target, source):
    if not (target_gsub := target.get("GSUB")) or not (source_gsub := source.get("GSUB")):
        return
    if not (target_sl := target_gsub.table.ScriptList) or not (source_sl := source_gsub.table.ScriptList):
        return
    target_scripts = {sr.ScriptTag: sr for sr in target_sl.ScriptRecord}
    if not (dflt_sr := target_scripts.get("DFLT")) or not (dflt_ls := dflt_sr.Script.DefaultLangSys):
        return

    for source_sr in source_sl.ScriptRecord:
        if not (sr := target_scripts.get(source_sr.ScriptTag)):
            sr = deepcopy(dflt_sr)
            sr.ScriptTag = source_sr.ScriptTag
            sr.Script.LangSysRecord = []
            target_sl.ScriptRecord.append(sr)
            target_scripts[source_sr.ScriptTag] = sr

        target_script = sr.Script
        if source_sr.Script.DefaultLangSys and not target_script.DefaultLangSys:
            target_script.DefaultLangSys = deepcopy(dflt_ls)

        existing = {lr.LangSysTag for lr in target_script.LangSysRecord}
        template = target_script.DefaultLangSys or dflt_ls
        for source_lr in source_sr.Script.LangSysRecord:
            if source_lr.LangSysTag not in existing:
                lr = copy(source_lr)
                lr.LangSys = deepcopy(template)
                target_script.LangSysRecord.append(lr)
                existing.add(source_lr.LangSysTag)


def normalize_gsub(font, feat_params):
    if not (gsub_table := font.get("GSUB")) or not gsub_table.table.FeatureList:
        return

    gsub_table.prune_features()
    gsub = gsub_table.table
    records = gsub.FeatureList.FeatureRecord
    order = sorted(range(len(records)), key=lambda i: records[i].FeatureTag)
    gsub.FeatureList.FeatureRecord = [records[i] for i in order]
    for fr in gsub.FeatureList.FeatureRecord:
        fr.Feature.FeatureParams = deepcopy(feat_params.get(fr.FeatureTag))

    if gsub.ScriptList:
        gsub.ScriptList.mapFeatures({old: new for new, old in enumerate(order)})
        for sr in gsub.ScriptList.ScriptRecord:
            for ls in (sr.Script.DefaultLangSys, *(lr.LangSys for lr in sr.Script.LangSysRecord)):
                if ls:
                    ls.FeatureIndex.sort()


def merge_meta(target, source):
    if target is None:
        return source

    for tag, value in source.data.items():
        if isinstance(value, str) and isinstance(existing := target.data.get(tag), str):
            tags = dict.fromkeys(t.strip() for t in f"{existing}, {value}".split(",") if t.strip())
            target.data[tag] = ", ".join(tags)
        else:
            target.data.setdefault(tag, value)

    return target


def fuse_fonts(base_path, extra_paths, output_path, *, cjk_narrow=False, no_liga=False):
    with ExitStack() as stack:
        base = stack.enter_context(TTFont(base_path, recalcBBoxes=False))
        head_font_revision = base["head"].fontRevision
        head_hint_flags = base["head"].flags & 0x000C
        x_avg_char_width = base["OS/2"].xAvgCharWidth

        feat_params = {}
        if (base_gsub := base.get("GSUB")) and base_gsub.table.FeatureList:
            if no_liga:
                keep = {fr.FeatureTag for fr in base_gsub.table.FeatureList.FeatureRecord} - {"calt"}
                base_gsub.subset_feature_tags(keep)
                base_gsub.prune_lookups()
            feat_params = {
                fr.FeatureTag: fr.Feature.FeatureParams
                for fr in base_gsub.table.FeatureList.FeatureRecord
                if fr.Feature.FeatureParams is not None
            }

        covered_cps = set(base.getBestCmap() or {}) | {0}
        fonts = [base]
        meta = None

        for extra_path in extra_paths:
            extra = stack.enter_context(TTFont(extra_path, recalcBBoxes=False))
            if (extra_meta := extra.get("meta")) is not None:
                meta = merge_meta(meta, extra_meta)
                del extra["meta"]

            if not (missing_cps := set(extra.getBestCmap() or {}) - covered_cps):
                extra.close()
                continue

            subsetter = subset.Subsetter(
                subset.Options(layout_features=CJK_FEATURES, hinting=False, bidi_closure=False)
            )
            subsetter.populate(unicodes=missing_cps)
            subsetter.subset(extra)
            covered_cps |= missing_cps
            fonts.append(extra)

        for extra in fonts[1:]:
            seed_gsub_scripts(base, extra)
        for extra in fonts[1:]:
            seed_gsub_scripts(extra, base)

        merged = merge.Merger().merge(fonts)

    normalize_gsub(merged, feat_params)

    if meta is not None:
        merged["meta"] = meta

    head = merged["head"]
    head.fontRevision = head_font_revision
    head.flags |= head_hint_flags
    os2 = merged["OS/2"]
    os2.xAvgCharWidth = x_avg_char_width
    os2.usMaxContext = maxCtxFont(merged)
    os2.recalcCodePageRanges(merged)
    os2.panose.bProportion = 0 if cjk_narrow else 9
    merged["post"].isFixedPitch = 0 if cjk_narrow else 1

    merged.save(output_path)


def main():
    parser = argparse.ArgumentParser(description="Fuse JetBrains Mono and Maple Mono")
    parser.add_argument("base_path", metavar="base", help="Base font path")
    parser.add_argument("extra_paths", metavar="extra", nargs="+", help="Extra font path")
    parser.add_argument("output_path", metavar="output", help="Output font path")
    parser.add_argument("--cjk-narrow", action="store_true", help="CJK narrow feature")
    parser.add_argument("--no-liga", action="store_true", help="No ligature feature")

    fuse_fonts(**vars(parser.parse_args()))


if __name__ == "__main__":
    main()
