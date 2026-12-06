#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG_NAME="sistema-integrado-mercados"
PKG_VERSION="1.2.1"
SERVICE_NAME="mercado-cliente-pdv.service"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
BUILD_ROOT="${ROOT_DIR}/build/deb_pkg"
OUT_DIR="${ROOT_DIR}/dist"
DEB_FILE="${OUT_DIR}/${PKG_NAME}_${PKG_VERSION}_${ARCH}.deb"

printf '%s\n' '=== [1/4] Rodando testes automatizados ==='
PYTHONPATH="${ROOT_DIR}" python3 -m unittest discover -s "${ROOT_DIR}/tests" -p "test_*.py" -v

printf '%s\n' '=== [2/4] Preparando estrutura do pacote .deb ==='
# A limpeza limita-se à área de trabalho do pacote. dist pode conter artefatos
# de usuário e jamais deve ser removido pelo build.
rm -rf "${BUILD_ROOT}"
mkdir -p "${BUILD_ROOT}/DEBIAN" \
         "${BUILD_ROOT}/opt/${PKG_NAME}" \
         "${BUILD_ROOT}/usr/local/bin" \
         "${BUILD_ROOT}/lib/systemd/system" \
         "${BUILD_ROOT}/var/lib/${PKG_NAME}/backups" \
         "${OUT_DIR}"

for d in core database modules servidor_lan cliente_pdv templates static; do
  if [ -d "${ROOT_DIR}/${d}" ]; then
    cp -r "${ROOT_DIR}/${d}" "${BUILD_ROOT}/opt/${PKG_NAME}/"
  fi
done
find "${BUILD_ROOT}/opt/${PKG_NAME}" -name "__pycache__" -type d -prune -exec rm -rf {} +
find "${BUILD_ROOT}/opt/${PKG_NAME}" -type d -exec chmod 0755 {} +
find "${BUILD_ROOT}/opt/${PKG_NAME}" -type f -exec chmod 0644 {} +
install -m 0644 "${ROOT_DIR}/packaging/${SERVICE_NAME}" "${BUILD_ROOT}/lib/systemd/system/${SERVICE_NAME}"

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
chmod 0755 "${BUILD_ROOT}/usr/local/bin/mercado-servidor-lan" "${BUILD_ROOT}/usr/local/bin/mercado-cliente-pdv"

printf '%s\n' '=== [3/4] Gerando metadados e scripts Debian ==='
cat <<EOF > "${BUILD_ROOT}/DEBIAN/control"
Package: ${PKG_NAME}
Version: ${PKG_VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Maintainer: Sistemas Integrado de Softwares <suporte@sistemaintegrado.local>
Depends: python3 (>= 3.10), python3-flask, systemd
Description: Sistema Integrado Mercados - Servidor LAN e Cliente PDV offline
 Sistema offline-first para mercados em rede local (LAN), com auditoria,
 estoque Kardex, fila persistente de vendas e serviço PDV separado.
EOF

cat <<'EOF' > "${BUILD_ROOT}/DEBIAN/postinst"
#!/usr/bin/env bash
set -e
SERVICE_NAME="mercado-cliente-pdv.service"
STATE_DIR="/var/lib/sistema-integrado-pdv"
GROUP_NAME="sistema-pdv"
USER_NAME="sistema-pdv"
if ! getent group "${GROUP_NAME}" >/dev/null; then
  addgroup --system "${GROUP_NAME}"
fi
if ! getent passwd "${USER_NAME}" >/dev/null; then
  adduser --system --ingroup "${GROUP_NAME}" --home "${STATE_DIR}" --no-create-home --shell /usr/sbin/nologin "${USER_NAME}"
fi
install -d -o "${USER_NAME}" -g "${GROUP_NAME}" -m 0700 "${STATE_DIR}"
install -d -o root -g root -m 0755 /etc/default
if [ ! -e /etc/default/sistema-integrado-pdv ]; then
  install -o root -g root -m 0600 /dev/null /etc/default/sistema-integrado-pdv
fi
if command -v deb-systemd-helper >/dev/null 2>&1; then
  deb-systemd-helper enable "${SERVICE_NAME}" >/dev/null || true
fi
if [ -d /run/systemd/system ] && command -v deb-systemd-invoke >/dev/null 2>&1; then
  deb-systemd-invoke start "${SERVICE_NAME}" || true
fi
exit 0
EOF

cat <<'EOF' > "${BUILD_ROOT}/DEBIAN/prerm"
#!/usr/bin/env bash
set -e
SERVICE_NAME="mercado-cliente-pdv.service"
case "${1:-}" in
  remove|upgrade|deconfigure)
    if [ -d /run/systemd/system ] && command -v deb-systemd-invoke >/dev/null 2>&1; then
      deb-systemd-invoke stop "${SERVICE_NAME}" || true
    fi
    ;;
esac
if [ "${1:-}" = "remove" ] && command -v deb-systemd-helper >/dev/null 2>&1; then
  deb-systemd-helper disable "${SERVICE_NAME}" >/dev/null || true
fi
exit 0
EOF

cat <<'EOF' > "${BUILD_ROOT}/DEBIAN/postrm"
#!/usr/bin/env bash
set -e
SERVICE_NAME="mercado-cliente-pdv.service"
if [ "${1:-}" = "purge" ] && command -v deb-systemd-helper >/dev/null 2>&1; then
  deb-systemd-helper purge "${SERVICE_NAME}" >/dev/null || true
fi
if command -v deb-systemd-invoke >/dev/null 2>&1; then
  deb-systemd-invoke daemon-reload >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 0755 "${BUILD_ROOT}/DEBIAN/postinst" "${BUILD_ROOT}/DEBIAN/prerm" "${BUILD_ROOT}/DEBIAN/postrm"

printf '%s\n' '=== [4/4] Gerando arquivo .deb ==='
rm -f "${DEB_FILE}"
dpkg-deb --build --root-owner-group "${BUILD_ROOT}" "${DEB_FILE}"
printf 'Pacote gerado: %s\n' "${DEB_FILE}"
