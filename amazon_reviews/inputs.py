"""Read product links / ASINs from text, CSV, Excel, or a pasted text box."""  
from __future__ import annotations  
import io  
from pathlib import Path  
import pandas as pd  
_LINK_COLUMNS = ("url", "link", "asin", "product url")  
def split_lines(text: str) -> list[str]:  
    return [ln.strip() for ln in (text or "").splitlines()  
            if ln.strip() and not ln.strip().startswith("#")]  
def _from_frame(df: pd.DataFrame) -> list[str]:  
    if df.empty:  
        return []  
    col = next((c for c in df.columns if str(c).strip().lower() in _LINK_COLUMNS), df.columns[0])  
    return [str(v).strip() for v in df[col].dropna() if str(v).strip()]  
def inputs_from_upload(name: str, data: bytes) -> list[str]:  
    suffix = Path(name).suffix.lower()  
    if suffix == ".csv":  
        return _from_frame(pd.read_csv(io.BytesIO(data)))  
    if suffix in (".xlsx", ".xls"):  
        return _from_frame(pd.read_excel(io.BytesIO(data)))  
    return split_lines(data.decode("utf-8", errors="ignore"))  
def read_inputs(file: str | None, inline: list[str]) -> list[str]:  
    items = [u for u in inline if u.strip()]  
    if file:  
        p = Path(file)  
        items += inputs_from_upload(p.name, p.read_bytes())  
    return items  
def dedupe_keep_order(items: list[str]) -> list[str]:  
    seen, out = set(), []  
    for it in items:  
        if it not in seen:  
            seen.add(it)  
            out.append(it)  
    return out