#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import csv
import sys
import unicodedata
from pathlib import Path
import shutil
from urllib.parse import urlparse

VYSTUP_DIR = "Vystup"
LOG_FILE = "prejmenovani_log.csv"
DEDUP_FILE = "vystup_bez_duplikatu.csv"
VSTUP_SOUBOR = "vstup.csv"
FALLBACK_ENCODINGS = ["utf-8-sig", "utf-8", "cp1250", "iso-8859-2", "latin1"]

def strip_bom(s: str) -> str:
    if not isinstance(s, str):
        return s
    return s.replace("\ufeff", "").strip()

def sanitize_manufacturer(manu: str, max_len: int = 10) -> str:
    if manu is None:
        return ""
    manu = manu.strip()
    nfkd = unicodedata.normalize('NFKD', manu)
    ascii_str = nfkd.encode('ASCII', 'ignore').decode('ASCII')
    out = []
    for ch in ascii_str:
        if ch.isalnum():
            out.append(ch.upper())
        elif ch in [' ', '-', '.', '/', '\\', '+']:
            out.append('_')
    cleaned = []
    prev_us = False
    for ch in out:
        if ch == '_':
            if not prev_us:
                cleaned.append(ch)
            prev_us = True
        else:
            cleaned.append(ch)
            prev_us = False
    result = ''.join(cleaned).strip('_')
    return result[:max_len] if len(result) > max_len else result

def try_read_text(path: Path):
    last_err = None
    for enc in FALLBACK_ENCODINGS:
        try:
            with path.open('r', encoding=enc, newline='') as f:
                return f.read(), enc
        except Exception as e:
            last_err = e
    raise last_err

def detect_delimiter_from_text(text: str, default=';'):
    try:
        sample = text[:4096]
        dialect = csv.Sniffer().sniff(sample, delimiters=";,|\t")
        return dialect.delimiter
    except Exception:
        return default

def read_rows(csv_path: Path):
    text, used_encoding = try_read_text(csv_path)
    delimiter = detect_delimiter_from_text(text)
    with csv_path.open('r', encoding=used_encoding, newline='') as f:
        reader = csv.reader(f, delimiter=delimiter)
        try:
            headers = next(reader)
        except StopIteration:
            return [], [], used_encoding, delimiter
        norm_headers = [strip_bom(h) for h in headers]
        rows = []
        for raw in reader:
            if len(raw) < len(norm_headers):
                raw += [''] * (len(norm_headers) - len(raw))
            row = {norm_headers[i]: strip_bom(raw[i]) for i in range(len(norm_headers))}
            rows.append(row)
    return norm_headers, rows, used_encoding, delimiter

def find_photo_columns(headers):
    primary = None
    use_col = None
    secondary = []
    for h in headers:
        h_clean = strip_bom(h)
        low = h_clean.lower()
        if low == "fotografie":
            primary = h_clean
        elif low == "fotografieuse":
            use_col = h_clean
        elif low.startswith("fotografie"):
            suf = low.replace("fotografie", "")
            if suf.isdigit():
                secondary.append((h_clean, int(suf)))
    secondary.sort(key=lambda x: x[1])
    return primary, use_col, [name for name, _ in secondary]

def looks_like_url(s: str) -> bool:
    if not s:
        return False
    try:
        u = urlparse(s)
        return u.scheme in ("http", "https") and bool(u.netloc)
    except Exception:
        return False

def basename_from_url(url: str) -> str:
    try:
        return Path(urlparse(url).path).name
    except Exception:
        return ""

def safe_copy(src: Path, dst: Path):
    if not dst.exists():
        shutil.copy2(src, dst)
        return str(dst.name), "copied"
    base, ext = dst.stem, dst.suffix
    i = 2
    while True:
        cand = dst.with_name(f"{base}_v{i}{ext}")
        if not cand.exists():
            shutil.copy2(src, cand)
            return str(cand.name), f"copied_collision_v{i}"
        i += 1

def main():
    work_dir = Path(__file__).resolve().parent
    csv_path = work_dir / VSTUP_SOUBOR
    if not csv_path.exists():
        print(f"Chyba: soubor '{VSTUP_SOUBOR}' nebyl nalezen ve složce {work_dir}")
        sys.exit(1)

    src_dir = work_dir
    out_dir = work_dir / VYSTUP_DIR
    out_dir.mkdir(exist_ok=True)

    headers, rows, used_encoding, delimiter = read_rows(csv_path)
    print(f"INFO: Načítám '{csv_path.name}' v kódování '{used_encoding}' s oddělovačem '{delimiter}'.")
    if not rows:
        print("CSV neobsahuje žádná data.")
        sys.exit(1)

    def find_col(name):
        for h in headers:
            if strip_bom(h).lower() == name.lower():
                return h
        return None

    col_cislo = find_col("Cislo")
    col_vyrobce = find_col("Vyrobce")
    if not col_cislo or not col_vyrobce:
        print("Chybí povinné sloupce 'Cislo' a/nebo 'Vyrobce' v CSV.")
        sys.exit(1)

    primary_col, use_col, secondary_cols = find_photo_columns(headers)
    aggregated = {}
    def resolve_name(src_val: str) -> str:
        return basename_from_url(src_val) if looks_like_url(src_val) else src_val

    for row in rows:
        cislo = (row.get(col_cislo) or "").strip()
        if not cislo:
            continue
        vyrobce_raw = (row.get(col_vyrobce) or "").strip()
        agg = aggregated.setdefault(cislo, {"Vyrobce": vyrobce_raw, "primary": [], "use": [], "secondary": []})

        if primary_col:
            pv = (row.get(primary_col) or "").strip()
            if pv:
                agg["primary"].append((pv, resolve_name(pv)))

        if use_col:
            uv = (row.get(use_col) or "").strip()
            if uv:
                agg["use"].append((uv, resolve_name(uv)))

        for sc in secondary_cols:
            sv = (row.get(sc) or "").strip()
            if sv:
                agg["secondary"].append((sv, resolve_name(sv)))

    any_product_has_primary = any(len(v["primary"]) > 0 for v in aggregated.values())

    log_rows = []
    log_header = [
        "cislo","vyrobce_raw","vyrobce_clean","source_group",
        "photo_source_value","resolved_source_file","assigned_foto_index",
        "new_filename","status","message"
    ]

    dedup_records = {}

    for cislo in sorted(aggregated.keys()):
        vyrobce_raw = aggregated[cislo]["Vyrobce"]
        vyrobce_clean = sanitize_manufacturer(vyrobce_raw, max_len=10)
        files_for_row = []
        use_file_for_row = ""

        has_primary_for_this = len(aggregated[cislo]["primary"]) > 0
        current_idx = 1 if has_primary_for_this else 2

        def process_items(items, group_label):
            nonlocal current_idx, files_for_row, use_file_for_row
            for src_val, resolved in items:
                src_path = None
                cand = src_dir / resolved
                if cand.exists():
                    src_path = cand
                else:
                    for p in src_dir.iterdir():
                        if p.is_file() and p.name.lower() == resolved.lower():
                            src_path = p
                            break
                if not src_path:
                    log_rows.append([cislo, vyrobce_raw, vyrobce_clean, group_label, src_val, resolved, "", "", "missing", "Soubor nebyl nalezen ve složce se scriptem."])
                    continue

                is_use_group = (group_label == "FotografieUse")
                is_ilustr = "ilustr" in resolved.lower()
                suffix_parts = []
                if is_use_group:
                    suffix_parts.append("use")
                if is_ilustr:
                    suffix_parts.append("ilustr")
                suffix_tag = ("_" + "_".join(suffix_parts)) if suffix_parts else ""

                foto_label = f"Foto{current_idx}"
                new_basename = f"{cislo}_{vyrobce_clean}{suffix_tag}_{foto_label}".strip("_")
                dst_path = out_dir / f"{new_basename}{src_path.suffix}"
                try:
                    final_name, status = safe_copy(src_path, dst_path)
                    files_for_row.append(final_name)
                    if is_use_group and not use_file_for_row:
                        use_file_for_row = final_name
                    log_rows.append([cislo, vyrobce_raw, vyrobce_clean, group_label, src_val, src_path.name, current_idx, final_name, status, ""])
                except Exception as e:
                    log_rows.append([cislo, vyrobce_raw, vyrobce_clean, group_label, src_val, src_path.name, current_idx, dst_path.name, "error", str(e)])
                finally:
                    current_idx += 1

        if has_primary_for_this:
            process_items(aggregated[cislo]["primary"], "primary(Fotografie)")
        if len(aggregated[cislo]["use"]) > 0:
            process_items(aggregated[cislo]["use"], "FotografieUse")
        process_items(aggregated[cislo]["secondary"], "secondary(Fotografie2+)")

        dedup_records[cislo] = {
            "Vyrobce": vyrobce_raw,
            "files": files_for_row,
            "use_file": use_file_for_row,
            "has_primary": has_primary_for_this
        }

    work_dir = Path(__file__).resolve().parent
    log_path = work_dir / LOG_FILE
    with log_path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, delimiter=';')
        writer.writerow(log_header)
        writer.writerows(log_rows)

    max_photos = max((len(v["files"]) for v in dedup_records.values()), default=0)

    # Header with explicit 'FotografieUse'
    if any_product_has_primary:
        numbered_after_use = [f"Fotografie{i}" for i in range(2, max_photos + 1)]
        dedup_header = ["Cislo", "Vyrobce", "Fotografie", "FotografieUse"] + numbered_after_use
    else:
        numbered_after_use = [f"Fotografie{i}" for i in range(2, max_photos + 2)] if max_photos > 0 else []
        dedup_header = ["Cislo", "Vyrobce", "FotografieUse"] + numbered_after_use

    dedup_path = work_dir / DEDUP_FILE
    with dedup_path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, delimiter=';')
        writer.writerow(dedup_header)
        for cislo in sorted(dedup_records.keys()):
            rec = dedup_records[cislo]
            vyrobce = rec["Vyrobce"]
            files = rec["files"]
            use_file = rec["use_file"]
            has_primary_for_this = rec["has_primary"]

            row = [cislo, vyrobce]

            if any_product_has_primary:
                if has_primary_for_this and files:
                    row.append(files[0])  # Fotografie
                    rest = files[1:]
                else:
                    row.append("")        # prázdná Fotografie
                    rest = files          # začíná od Foto2
            else:
                rest = files

            # FotografieUse (duplicitní hodnota nevadí)
            row.append(use_file)

            # dojeď číslované
            row += rest

            # dorovnat prázdnými do délky hlavičky
            if any_product_has_primary:
                need_len = 2 + 1 + 1 + len(numbered_after_use)  # Cislo,Vyrobce,Fotografie,FotografieUse, Fotografie2..N
            else:
                need_len = 2 + 1 + len(numbered_after_use)      # Cislo,Vyrobce,FotografieUse, Fotografie2..N
            row += [""] * (need_len - len(row))

            writer.writerow(row)

    print("Hotovo.")
    print(f"- Výstupní složka s fotkami: {work_dir / VYSTUP_DIR}")
    print(f"- Log: {log_path}")
    print(f"- Deduplikovaný CSV výstup: {dedup_path}")

if __name__ == "__main__":
    main()
