# AgentWorkbench VS Code Extension — Marketplace & Private Release

## 1. Publikasi Marketplace (publik)

Prasyarat:
- Akun publisher di Visual Studio Marketplace (`publisher` pada `package.json` = `agentworkbench`).
- Personal Access Token (Azure DevOps) dengan scope **Marketplace → Manage** disimpan di env `VSCE_PAT`.
- Ikon marketplace: `media/icon.png` (128×128 PNG). Repo ini menyertakan `media/agent.svg`; konversi ke PNG sebelum publikasi publik.

Langkah:
```bash
export VSCE_PAT=xxxxxxxx
./scripts/publish-marketplace.sh
```

Script akan: install dependency, typecheck, compile, `vsce ls` (verifikasi paket), lalu `vsce publish`.

Checklist sebelum publish:
- [ ] `npm run typecheck && npm run compile` lulus.
- [ ] `README.md`, `CHANGELOG.md`, `LICENSE` ada dan benar.
- [ ] `repository`, `homepage`, `bugs` valid.
- [ ] `engines.vscode` sesuai kebijakan kompatibilitas (saat ini `^1.85.0`).
- [ ] Ikon PNG 128×128 tersedia (opsional tetapi disarankan).
- [ ] Uji manual di Extension Development Host (login, chat streaming, index, search).

## 2. Rilis VSIX privat

Untuk distribusi internal tanpa marketplace:
```bash
./scripts/package-vsix.sh
# artifacts/agentworkbench-vscode-<versi>.vsix
# artifacts/agentworkbench-vscode-<versi>.vsix.sha256
```
Instalasi:
```bash
code --install-extension artifacts/agentworkbench-vscode-0.3.0.vsix
```
Atau unggah VSIX + checksum ke artifact server/internal release. Verifikasi checksum:
```bash
sha256sum -c artifacts/agentworkbench-vscode-0.3.0.vsix.sha256
```

## 3. Kebijakan kompatibilitas & update

- **Gateway minimum**: extension memeriksa `GET /health` saat login dan memberi peringatan bila `version` gateway < `2.18.0`.
- **VS Code minimum**: `^1.85.0` (API yang dipakai: WebviewView, SecretStorage, workspace.fs).
- **Semantic versioning extension**:
  - Patch: perbaikan bug tanpa perubahan API.
  - Minor: fitur baru kompatibel (contoh 0.3.0: project indexing/search).
  - Major: perubahan yang memerlukan gateway lebih baru atau menghapus setting.
- **Update policy**: pengguna marketplace menerima update otomatis; pengguna VSIX privat memperbarui manual. Semua rilis mencantumkan versi gateway minimum di `CHANGELOG.md`.
- **Rollback**: simpan VSIX versi sebelumnya; gateway tidak menyimpan state extension sehingga rollback aman.

## 4. Dukungan & keamanan

- API key disimpan di VS Code SecretStorage, tidak pernah dikirim ke pihak ketiga selain gateway yang dikonfigurasi.
- Index proyek dikirim ke gateway milik pengguna; tidak ada telemetry eksternal.
- Laporkan masalah: `https://github.com/gerrysereal/AgentWorkbench/issues`.
