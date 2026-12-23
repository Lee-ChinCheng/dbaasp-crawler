"""工具定義與 dispatch：agent 唯一能碰資料的途徑。

每個工具的參數都以 JSON Schema 宣告並在執行前驗證，
agent 的行為空間被完全限制在這組工具內，
不可能產生未經 SQL 驗證的資料。

注意 resolve_target 與 search_peptides 的分工：
  resolve_target  負責模糊比對（別名 -> 真實字串）
  search_peptides 只接受已驗證的真實字串，不做任何模糊比對
這道分界是刻意的——模糊性只允許存在於對齊階段。
"""
from __future__ import annotations

import os

from core import query as Q
from core.resolve import resolve_target as _resolve

MAX_SPECIES = 12          # 一次查詢最多帶幾個 target，控制 prompt 體積

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "resolve_target",
            "description": (
                "Map a target organism name (any form: abbreviation like MRSA, "
                "common name, misspelling, or scientific name) to the exact "
                "species strings that actually exist in the database. "
                "ALWAYS call this before search_peptides. Returns each match "
                "with how many assay records it has."),
            "parameters": {
                "type": "object",
                "properties": {
                    "term": {"type": "string",
                             "description": "The organism name to resolve"},
                    "limit": {"type": "integer",
                              "description": "Max matches (default 8)"},
                },
                "required": ["term"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_peptides",
            "description": (
                "Search antimicrobial peptide activity records. The 'species' "
                "values MUST come from resolve_target output verbatim; this "
                "tool does no fuzzy matching. Returns counts plus a small "
                "sample of rows, never the full result set."),
            "parameters": {
                "type": "object",
                "properties": {
                    "species": {
                        "type": "array", "items": {"type": "string"},
                        "description": "Exact species strings from resolve_target"},
                    "measure": {"type": "string",
                                "description": "MIC, MBC, IC50, ..."},
                    "conc_max_um": {"type": "number",
                                    "description": "Max concentration in µM"},
                    "conc_min_um": {"type": "number"},
                    "length_min": {"type": "integer"},
                    "length_max": {"type": "integer"},
                    "gram": {"type": "string", "enum": ["Gram+", "Gram-"]},
                    "synthesis_type": {"type": "string",
                                       "enum": ["Synthetic", "Ribosomal"]},
                    "exclude_cytotoxic": {
                        "type": "boolean",
                        "description": (
                            "Set true for 'non-toxic', 'non-hemolytic' or "
                            "'safe' requirements. Excludes peptides that have "
                            "any recorded activity against mammalian cells or "
                            "erythrocytes. Prefer this over calling "
                            "check_cytotoxicity separately.")},
                    "limit": {"type": "integer",
                              "description": "Sample rows to return, max 25"},
                },
                "required": ["species"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_cytotoxicity",
            "description": (
                "Given peptide IDs, report which ones have recorded activity "
                "against mammalian cells or erythrocytes. Use this for "
                "'non-toxic' or 'non-hemolytic' requirements. "
                "You MUST pass dbaasp_ids: take the 'id' field from the rows "
                "returned by search_peptides. Never call this with no "
                "arguments."),
            "parameters": {
                "type": "object",
                "properties": {
                    "dbaasp_ids": {
                        "type": "array", "items": {"type": "string"},
                        "description": ("Peptide IDs from search_peptides "
                                        "rows[].id, e.g. ['DBAASPS_75']")},
                },
                "required": ["dbaasp_ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_peptide",
            "description": (
                "Full record for one peptide: sequence, physicochemical "
                "properties, assays, and its DBAASP source URL."),
            "parameters": {
                "type": "object",
                "properties": {
                    "dbaasp_id": {"type": "string",
                                  "description": ("e.g. DBAASPS_75; the "
                                                  "prefix is ignored, so 75 "
                                                  "also works")},
                },
                "required": ["dbaasp_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_csv",
            "description": (
                "Write the FULL result set to a CSV file. Use this when the "
                "user wants the data. The file is produced directly by SQL; "
                "only the row count comes back here."),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string",
                                 "description": "Output name, e.g. mrsa_hits"},
                    "species": {"type": "array", "items": {"type": "string"}},
                    "measure": {"type": "string"},
                    "conc_max_um": {"type": "number"},
                    "length_min": {"type": "integer"},
                    "length_max": {"type": "integer"},
                    "gram": {"type": "string", "enum": ["Gram+", "Gram-"]},
                    "exclude_cytotoxic": {"type": "boolean"},
                },
                "required": ["filename", "species"],
            },
        },
    },
]

OUTPUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output_csv")


class ToolError(ValueError):
    pass


# 參數缺漏時給模型「怎麼修」而不只是「哪裡錯」。
# 實測模型會把同一個錯誤重複犯三次，因為原本的錯誤訊息沒有可操作的指示。
_HINT = {
    "dbaasp_ids": ('Pass the "id" values from the rows returned by '
                   'search_peptides, e.g. {"dbaasp_ids": ["DBAASPS_75", '
                   '"DBAASPS_80"]}'),
    "species": ('Call resolve_target first, then copy its matches[].species '
                'strings verbatim, e.g. {"species": ["Escherichia coli"]}'),
    "term": 'e.g. {"term": "MRSA"}',
    "dbaasp_id": 'e.g. {"dbaasp_id": "DBAASPS_75"}',
    "filename": 'e.g. {"filename": "mrsa_hits"}',
}


def _require(args, key, types):
    if key not in args or args[key] in (None, "", []):
        raise ToolError(f"Missing required argument '{key}'. "
                        f"{_HINT.get(key, '')}")
    if not isinstance(args[key], types):
        raise ToolError(
            f"Argument '{key}' has wrong type "
            f"({type(args[key]).__name__}). {_HINT.get(key, '')}")
    return args[key]


def _species(args):
    sp = _require(args, "species", list)
    sp = [s for s in sp if isinstance(s, str) and s.strip()]
    if not sp:
        raise ToolError("species 不可為空；請先呼叫 resolve_target")
    return sp[:MAX_SPECIES]


def run_tool(name: str, args: dict, db_path: str = None) -> dict:
    """執行工具並回傳精簡結果。回傳體積刻意壓小以配合 8k context。"""
    if name == "resolve_target":
        term = _require(args, "term", str)
        ms = _resolve(term, limit=min(int(args.get("limit", 8)), 15),
                      db_path=db_path)
        return {
            "term": term,
            "n_matches": len(ms),
            "total_assays": sum(m.n_activities for m in ms),
            "matches": [{"species": m.species_display,
                         "n_assays": m.n_activities,
                         "kind": m.kind,
                         "score": m.score} for m in ms],
            "note": ("No confident match in the database. Try the scientific "
                     "name." if not ms else
                     "Use these exact 'species' strings in search_peptides."),
        }

    if name == "search_peptides":
        res = Q.search_peptides(
            species=_species(args),
            measure=args.get("measure"),
            conc_max_um=args.get("conc_max_um"),
            conc_min_um=args.get("conc_min_um"),
            length_min=args.get("length_min"),
            length_max=args.get("length_max"),
            gram=args.get("gram"),
            synthesis_type=args.get("synthesis_type"),
            exclude_cytotoxic=bool(args.get("exclude_cytotoxic")),
            limit=min(int(args.get("limit", 15)), Q.MAX_ROWS),
            db_path=db_path)
        res.pop("_filter", None)
        res["rows"] = [{"id": r["web_id"], "seq": r["sequence"],
                        "len": r["length"], "species": r["species"],
                        "measure": r["measure"], "conc_um": r["conc_um"]}
                       for r in res["rows"]]
        return res

    if name == "check_cytotoxicity":
        ids = _require(args, "dbaasp_ids", list)[:50]
        r = Q.cytotoxicity(ids, db_path=db_path)
        return {"n_checked": len(ids),
                "n_with_toxicity_records": r["n_with_records"],
                "clean_ids": r["clean"][:30],
                "examples": r["with_records"][:8]}

    if name == "get_peptide":
        p = Q.get_peptide(_require(args, "dbaasp_id", str), db_path=db_path)
        if "error" in p:
            return p
        return {k: p[k] for k in (
            "web_id", "numeric_id", "name", "sequence", "length", "n_terminus",
            "c_terminus", "synthesis_type", "mol_weight", "net_charge",
            "isoelectric_point", "norm_hydrophobicity", "url", "activities")
            if k in p}

    if name == "export_csv":
        fn = _require(args, "filename", str)
        fn = os.path.basename(fn).replace("..", "")      # 防路徑穿越
        if not fn.endswith(".csv"):
            fn += ".csv"
        out = os.path.join(OUTPUT_DIR, fn)
        r = Q.export_csv(
            out, species=_species(args), measure=args.get("measure"),
            conc_max_um=args.get("conc_max_um"),
            length_min=args.get("length_min"),
            length_max=args.get("length_max"), gram=args.get("gram"),
            exclude_cytotoxic=bool(args.get("exclude_cytotoxic")),
            db_path=db_path)
        if r["path"]:
            r["path"] = os.path.relpath(r["path"], os.path.dirname(OUTPUT_DIR))
        return r

    raise ToolError(f"未知的工具：{name}")
