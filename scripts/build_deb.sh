#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG_NAME="sistema-integrado-mercados"
PKG_VERSION="1.2.1"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
BUILD_ROOT="${ROOT_DIR}/build/deb_pkg"
OUT_DIR="${ROOT_DIR}/dist"

echo "=== [1/4] Rodando testes automatizados ==="
PYTHONPATH="${ROOT_DIR}" python3 -m unittest discover -s "${ROOT_DIR}/tests" -p "test_*.py" -v

echo "=== [2/4] Preparando estrutura do pacote .deb ==="
rm -rf "${BUILD_ROOT}" "${OUT_DIR}"
mkdir -p "${BUILD_ROOT}/DEBIAN" \
         "${BUILD_ROOT}/opt/${PKG_NAME}" \
         "${BUILD_ROOT}/usr/local/bin" \
         "${BUILD_ROOT}/var/lib/${PKG_NAME}/backups" \
         "${OUT_DIR}"

# Correção auditoria: a pasta "static" não existe no projeto e o "cp -r" falhava (set -e), abortando a geração
# do .deb. Copia só o que existe, sem __pycache__, e ajusta permissões (755 pastas / 644 arquivos).
for d in core database modules servidor_lan cliente_pdv templates static; do
  if [ -d "${ROOT_DIR}/${d}" ]; then
    cp -r "${ROOT_DIR}/${d}" "${BUILD_ROOT}/opt/${PKG_NAME}/"
  fi
done
find "${BUILD_ROOT}/opt/${PKG_NAME}" -name "__pycache__" -type d -prune -exec rm -rf {} +
find "${BUILD_ROOT}/opt/${PKG_NAME}" -type d -exec chmod 0755 {} +
find "${BUILD_ROOT}/opt/${PKG_NAME}" -type f -exec chmod 0644 {} +

cat <<EOF > "${BUILD_ROOT}/usr/local/bin/mercado-servidor-lan"
#!/usr/bin/env bash
export PYTHONPATH="/opt/${PKG_NAME}:\${PYTHONPATH:-}"
exec python3 /opt/${PKG_NAME}/servidor_lan/app.py "\$@"
EOF

cat <<EOF > "${BUILD_ROOT}/usr/local/bin/mercado-cliente-pdv"
#!/usr/bin/env bash
export PYTHONPATH="/opt/${PKG_NAME}:\${PYTHONPATH:-}"
exec python3 /opt/${PKG_NAME}/cliente_pdv/pdv_app.py "\$@"
EOF

chmod +x "${BUILD_ROOT}/usr/local/bin/mercado-servidor-lan" "${BUILD_ROOT}/usr/local/bin/mercado-cliente-pdv"

echo "=== [3/4] Gerando DEBIAN/control e DEBIAN/postinst ==="
cat <<EOF > "${BUILD_ROOT}/DEBIAN/control"
Package: ${PKG_NAME}
Version: ${PKG_VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Maintainer: Sistemas Integrado de Softwares <suporte@sistemaintegrado.local>
Depends: python3 (>= 3.10), python3-flask
Description: Sistema Integrado Mercados - Servidor LAN e Cliente PDV offline
 Sistema offline-first para mercados em rede local (LAN), com auditoria,
 estoque Kardex, crediario/CRM, financeiro, fiscal/conferencia, TEF,
 permissoes por usuario, backup SQLite e importacao/exportacao CSV.
EOF

cat <<EOF > "${BUILD_ROOT}/DEBIAN/postinst"
#!/usr/bin/env bash
set -e
mkdir -p /var/lib/${PKG_NAME}/backups
chmod 0775 /var/lib/${PKG_NAME} /var/lib/${PKG_NAME}/backups
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postinst"

echo "=== [4/4] Gerando arquivo .deb ==="
DEB_FILE="${OUT_DIR}/${PKG_NAME}_${PKG_VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "${BUILD_ROOT}" "${DEB_FILE}"
echo "Pacote gerado: ${DEB_FILE}"
