import re

CORE_TABLES = {"users", "orders", "payments", "invoices", "ledger", "transactions", "accounts", "auth_tokens"}
FORBIDDEN_DDL_RE = re.compile(
    r"\b(DROP\s+(?:TABLE|DATABASE|SCHEMA|INDEX|VIEW|TRIGGER|FUNCTION)|TRUNCATE\s+TABLE|ALTER\s+SYSTEM|GRANT\s+|REVOKE\s+|DELETE\s+FROM)\b",
    re.IGNORECASE,
)


def validate_ddl_proposal(sql_text: str) -> str:
    clean = (sql_text or "").strip()
    if not clean:
        return "Input SQL kosong. Masukkan skema DDL atau query SQL untuk divalidasi."

    lines: list[str] = ["### Hasil Validasi SQL / DDL (AST & Policy Engine)"]
    blocked: list[str] = []
    warnings: list[str] = []

    detected_tables = set(
        m.group(1).lower().split(".")[-1]
        for m in re.finditer(r"\b(?:CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|ALTER\s+TABLE|UPDATE|INSERT\s+INTO|FROM)\s+([A-Za-z0-9_.\"']+)", clean, re.IGNORECASE)
    )
    core_hits = sorted(t for t in detected_tables if t in CORE_TABLES)
    if core_hits:
        warnings.append(
            f"Tabel CORE terdeteksi ({', '.join(f'`{t}`' for t in core_hits)}): wajib backup/snapshot, maintenance window, dan verifikasi `SET lock_timeout = '3s'`."
        )

    for m in FORBIDDEN_DDL_RE.finditer(clean):
        stmt = re.sub(r"\s+", " ", m.group(0)).strip()
        blocked.append(f"`{stmt}` — operasi destruktif/perubahan hak akses berisiko tinggi (lock / kehilangan data / breaking change).")

    if re.search(r"\bFLOAT\b|\bDOUBLE\s+PRECISION\b|\bREAL\b", clean, re.IGNORECASE):
        warnings.append("Tipe floating-point (`FLOAT`/`REAL`) terdeteksi: gunakan `NUMERIC(14,2)` atau `BIGINT` (satuan sen) untuk nilai moneter.")

    if re.search(r"\bSERIAL\b", clean, re.IGNORECASE):
        warnings.append("Tipe `SERIAL` terdeteksi: pertimbangkan `BIGINT GENERATED ALWAYS AS IDENTITY` untuk skalabilitas & keamanan sequence.")

    if re.search(r"\bREFERENCES\s+[A-Za-z0-9_.\"]+", clean, re.IGNORECASE) and not re.search(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", clean, re.IGNORECASE):
        warnings.append("Foreign key terdeteksi tanpa `CREATE INDEX` terpisah: tambahkan index pada kolom FK (gunakan `CREATE INDEX CONCURRENTLY` di produksi).")

    status = "REJECTED" if blocked else ("WARNING" if warnings else "APPROVED")
    lines.append(f"- **Status:** **{status}**")
    if detected_tables:
        lines.append(f"- **Tabel Terdeteksi:** {', '.join(f'`{t}`' for t in sorted(detected_tables))}")

    if blocked:
        lines.append("\n#### Pelanggaran Kebijakan (`[BLOCKED]`)")
        lines.extend(f"- `[BLOCKED]` {b}" for b in blocked)

    if warnings:
        lines.append("\n#### Peringatan Desain & Lock")
        lines.extend(f"- {w}" for w in warnings)

    if not blocked and not warnings:
        lines.append("- Tidak ditemukan pelanggaran kebijakan destruktif maupun peringatan desain mayor.")

    return "\n".join(lines)
