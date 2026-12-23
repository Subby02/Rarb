#!/usr/bin/env bash
# 리눅스 서버(systemd)에 rarb를 설치하고 자동 실행을 등록합니다. 다시 실행하면 업데이트됩니다.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"

if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

if ! command -v systemctl >/dev/null; then
    echo "systemd가 없는 서버라 자동 실행을 등록할 수 없습니다." >&2
    exit 1
fi

UV="$(command -v uv || true)"
[ -n "$UV" ] || UV="$HOME/.local/bin/uv"
if [ ! -x "$UV" ]; then
    echo "uv가 필요합니다. 아래 명령으로 설치한 뒤 다시 실행하세요." >&2
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    exit 1
fi

echo "[1/3] 파이썬 환경 준비"
"$UV" sync --frozen --no-dev
if [ -f .env ]; then
    chmod 600 .env
else
    echo "  .env가 없습니다. 조합1과 4는 수집하지 않습니다."
fi

echo "[2/3] 이 서버에서 두 거래소에 접속되는지 확인"
if ! .venv/bin/python -m rarb margin >/dev/null; then
    echo "거래소 접속에 실패했습니다. 바이비트가 이 서버의 국가를 차단했을 수 있습니다." >&2
    exit 1
fi

echo "[3/3] 자동 실행 등록"
sed -e "s|@USER@|$(id -un)|g" -e "s|@DIR@|$DIR|g" deploy/rarb.service \
    | $SUDO tee /etc/systemd/system/rarb.service >/dev/null
$SUDO systemctl daemon-reload
$SUDO systemctl enable rarb
$SUDO systemctl restart rarb

cat <<EOF

완료했습니다. 서버가 재부팅돼도 자동으로 시작합니다.
  상태:    systemctl status rarb
  로그:    ${SUDO:+$SUDO }journalctl -u rarb -f
  통계:    cd "$DIR" && .venv/bin/python -m rarb stats
  재시작:  ${SUDO:+$SUDO }systemctl restart rarb   (config.toml이나 .env를 바꾼 뒤)
  중지:    ${SUDO:+$SUDO }systemctl disable --now rarb
EOF
