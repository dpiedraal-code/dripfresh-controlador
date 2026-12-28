#!/bin/bash
# Instala o actualiza el controlador en Ubuntu o Raspberry Pi OS.
# Uso: sudo bash instalar.sh prueba | cable | lora
#   prueba = sensor SHT31 en los pines   cable = sensor RS485   lora = sensores LoRaWAN con antena central
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Ejecuta: sudo bash instalar.sh"; exit 1; }
cd "$(dirname "$0")"
MODO="${1:-}"
case "$MODO" in
  prueba) SENSOR='{"tipo": "sht31"}' ;;
  cable) SENSOR='{"tipo": "modbus", "puerto": "/dev/ttyUSB0", "baudios": 9600, "paridad": "N", "direccion": 1, "funcion": 3, "registro_humedad": 0, "registro_temperatura": 1, "escala": 0.1}' ;;
  lora) SENSOR='{"tipo": "lora", "servidor": "IP-DE-LA-ANTENA", "puerto_mqtt": 1883, "usuario": "", "clave": "", "tema": "application/+/device/+/event/up", "campo_humedad": "Hum_SHT", "campo_temperatura": "TempC_SHT", "caduca": 600}' ;;
  *) echo "Falta el tipo de sensor: sudo bash instalar.sh prueba | cable | lora"; exit 1 ;;
esac
. /etc/os-release
# Con escritorio, la app se abre dentro de él; sin escritorio, ocupa la pantalla directamente
ESCRITORIO=no
if [ -e /etc/systemd/system/display-manager.service ] && [ "$(systemctl get-default)" = graphical.target ]; then ESCRITORIO=si; fi

apt-get update
apt-get install -y python3-gpiozero python3-lgpio python3-serial python3-smbus fonts-inter curl
[ "$ESCRITORIO" = si ] || apt-get install -y cage
if [ "$ID" = ubuntu ]; then
  # En Ubuntu, Chromium solo se distribuye como snap
  apt-get install -y snapd
  snap install chromium
  NAVEGADOR=/snap/bin/chromium
else
  NAVEGADOR=chromium
  apt-cache show chromium >/dev/null 2>&1 || NAVEGADOR=chromium-browser
  apt-get install -y "$NAVEGADOR"
fi

id nebulizador >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin nebulizador
id panel >/dev/null 2>&1 || useradd --create-home --shell /usr/sbin/nologin panel
for g in gpio dialout i2c; do getent group $g >/dev/null && usermod -aG $g nebulizador; done
for g in video render input; do getent group $g >/dev/null && usermod -aG $g panel; done

install -d /opt/nebulizador /etc/nebulizador
install -m 644 controlador.py ayudante.py index.html /opt/nebulizador/
if [ -f /etc/nebulizador/config.json ]; then
  # Actualización: conserva PIN y ajustes; solo cambia el sensor si es de otro tipo
  SENSOR="$SENSOR" python3 - <<'P'
import json, os
r = "/etc/nebulizador/config.json"
c, s = json.load(open(r)), json.loads(os.environ["SENSOR"])
if c["sensor"]["tipo"] != s["tipo"]:
    c["sensor"] = s
c.setdefault("actualizaciones", "https://raw.githubusercontent.com/dpiedraal-code/dripfresh-controlador/main/version.json")
c.setdefault("actualizar_solo", True)
json.dump(c, open(r, "w"), indent=2, ensure_ascii=False)
P
else
  # Cada equipo nace con su propio PIN
  PIN=$(python3 -c 'import secrets; print(f"{secrets.randbelow(10**6):06d}")')
  sed -e "s/PIN_UNICO/$PIN/" -e "s|SENSOR|$SENSOR|" config.ejemplo.json > /etc/nebulizador/config.json
fi
if [ -f logo.png ]; then install -m 644 logo.png /etc/nebulizador/logo.png; fi
chown root:nebulizador /etc/nebulizador/config.json
chmod 640 /etc/nebulizador/config.json

command -v raspi-config >/dev/null && raspi-config nonint do_i2c 0
if command -v raspi-config >/dev/null; then raspi-config nonint do_wifi_country ES || true; fi
timedatectl set-timezone Europe/Madrid
printf '%s\n' 'SUBSYSTEM=="rtc", GROUP="nebulizador", MODE="0660"' 'SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="nebulizador", MODE="0660"' 'SUBSYSTEM=="i2c-dev", GROUP="nebulizador", MODE="0660"' > /etc/udev/rules.d/90-nebulizador.rules
install -d /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15\n' > /etc/systemd/system.conf.d/nebulizador.conf

cat > /etc/systemd/system/nebulizador.service <<'E'
[Unit]
Description=Controlador de nebulización
StartLimitIntervalSec=0
[Service]
Type=notify
User=nebulizador
ExecStart=/usr/bin/python3 /opt/nebulizador/controlador.py
WorkingDirectory=/var/lib/nebulizador
StateDirectory=nebulizador
AmbientCapabilities=CAP_SYS_TIME
CapabilityBoundingSet=CAP_SYS_TIME
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
WatchdogSec=10
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
E

cat > /etc/systemd/system/nebulizador-ayudante.service <<'E'
[Unit]
Description=Ayudante de wifi, apagado y actualizaciones
After=network.target
[Service]
ExecStart=/usr/bin/python3 /opt/nebulizador/ayudante.py
PrivateTmp=yes
ProtectHome=yes
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
E

cat > /opt/nebulizador/panel.sh <<E
#!/bin/sh
# Espera a que el controlador responda y abre la app a pantalla completa
until curl -s -o /dev/null http://127.0.0.1:8080/; do sleep 1; done
exec $NAVEGADOR --kiosk --ozone-platform-hint=auto --password-store=basic --noerrdialogs --disable-infobars --no-first-run --incognito --disable-pinch http://127.0.0.1:8080/
E
chmod 755 /opt/nebulizador/panel.sh

if [ "$ESCRITORIO" = si ]; then
  systemctl disable nebulizador-panel >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/nebulizador-panel.service
  cat > /usr/share/applications/dripfresh.desktop <<'E'
[Desktop Entry]
Type=Application
Name=Drip&Fresh
Exec=/opt/nebulizador/panel.sh
Icon=applications-other
Categories=Utility;
E
  install -d /etc/xdg/autostart
  cp /usr/share/applications/dripfresh.desktop /etc/xdg/autostart/dripfresh.desktop
else
cat > /etc/systemd/system/nebulizador-panel.service <<E
[Unit]
Description=Pantalla táctil del controlador
After=nebulizador.service systemd-user-sessions.service
Conflicts=getty@tty1.service
[Service]
User=panel
PAMName=login
TTYPath=/dev/tty1
StandardInput=tty
ExecStart=/usr/bin/cage -- /opt/nebulizador/panel.sh
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
E

fi

systemctl daemon-reload
systemctl enable nebulizador nebulizador-ayudante
if [ "$ESCRITORIO" = no ]; then
  systemctl disable getty@tty1.service >/dev/null 2>&1 || true
  systemctl enable nebulizador-panel
fi
echo
echo "Instalado. Sensor: $MODO. Configuración en /etc/nebulizador/config.json. Reinicia con: sudo reboot"
