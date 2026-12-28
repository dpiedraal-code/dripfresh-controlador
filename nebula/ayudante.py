#!/usr/bin/env python3
"""Tareas que exigen permisos de administrador: wifi, apagar y actualizar.
Atiende solo órdenes fijas del controlador por un socket local."""
import base64, fcntl, grp, hashlib, io, json, logging, os, re, secrets, select, shutil, socket, struct, subprocess, sys, threading, time, urllib.request, zipfile, zlib
from pathlib import Path

SOCKET = "/run/nebulizador-ayudante.sock"
APP = Path("/opt/nebulizador")
NUEVA = Path("/var/lib/nebulizador/nueva.zip")
AP = "dripfresh-ap"
CONFIG = Path("/etc/nebulizador/config.json")
MAXIMO = 3_000_000
ULTIMA = Path("/etc/nebulizador/ultima-busqueda")
CADA = 15 * 86400
FICHEROS = {"controlador.py", "ayudante.py", "index.html"}          # lo que se instala
OTROS = {"instalar.sh", "config.ejemplo.json", "LEEME.md", "PROBAR-EN-WINDOWS.bat", "SIMULADOR.html", "logo.png"}
# Pantalla cerrada: el equipo arranca directamente en la app, sin escritorio debajo
PANTALLA = Path("/etc/nebulizador/pantalla.json")
ESCRITORIO = Path("/etc/systemd/system/display-manager.service")
AUTOARRANQUE = Path("/etc/xdg/autostart/dripfresh.desktop")
UNIDAD = Path("/etc/systemd/system/nebulizador-panel.service")
UNIDAD_LOGO = Path("/etc/systemd/system/nebulizador-logo.service")
SIN_CONSOLAS = Path("/etc/systemd/logind.conf.d/nebulizador.conf")
POLITICAS = [Path("/etc/chromium/policies/managed/dripfresh.json"), Path("/etc/chromium-browser/policies/managed/dripfresh.json")]
INI, FIN = "# dripfresh pantalla de pines: inicio", "# dripfresh pantalla de pines: fin"
REGLA_VIEJA = Path("/etc/udev/rules.d/91-dripfresh-tactil.rules")   # hecha con la imagen cortada: hay que repetir el ajuste
REGLA_TACTIL = Path("/etc/udev/rules.d/92-dripfresh-tactil.rules")
# Puntero transparente de 1x1, en formato Xcursor
CURSOR = b"Xcur" + struct.pack("<15I", 16, 0x10000, 1, 0xFFFD0002, 24, 28, 36, 0xFFFD0002, 24, 1, 1, 1, 0, 0, 0) + bytes(4)
PANEL_SH = r"""#!/bin/sh
# Sin escritorio lo llama el servicio con "cage": elige la pantalla y se vuelve a llamar dentro de ella
if [ "$1" = cage ]; then
  if grep -qs "dripfresh pantalla de pines: inicio" /boot/firmware/config.txt /boot/config.txt; then
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
      S=$(ls -d /sys/class/drm/card*-SPI-* 2>/dev/null | head -n 1)
      [ -n "$S" ] && break
      sleep 1
    done
    if [ -n "$S" ]; then
      S=${S##*/}
      export WLR_DRM_DEVICES="/dev/dri/${S%%-*}" WLR_RENDERER=pixman DRIPFRESH_PINES=1
      # cage se cierra al cambiarle la frecuencia a esta pantalla; labwc no
      if command -v labwc >/dev/null && command -v wlr-randr >/dev/null; then
        export DRIPFRESH_SPI="${S#*-}" XCURSOR_PATH=/opt/nebulizador/labwc XCURSOR_THEME=vacio XCURSOR_SIZE=24
        exec labwc -C /opt/nebulizador/labwc -s "$0"
      fi
    fi
  fi
  exec /usr/bin/cage -- "$0"
fi
until curl -s -o /dev/null http://127.0.0.1:PUERTO/; do sleep 1; done
set --
[ -n "$WAYLAND_DISPLAY" ] && set -- --ozone-platform=wayland
if [ -n "$DRIPFRESH_SPI" ]; then
  # Esta pantalla declara una frecuencia casi nula y sin esto la app iría a tirones
  wlr-randr --output "$DRIPFRESH_SPI" --custom-mode 480x320@30Hz || true
  # El logo sigue a la vista mientras se abre el navegador
  command -v swaybg >/dev/null && swaybg -i /opt/nebulizador/logo.png -m center -c '#055296' &
fi
[ -n "$DRIPFRESH_PINES" ] && set -- "$@" --disable-gpu --force-device-scale-factor=0.94   # Chromium no baja de 500 de ancho
[ -n "$DRIPFRESH_SPI" ] || SALTA=exec
$SALTA NAVEGADOR "$@" --kiosk --password-store=basic --noerrdialogs --disable-infobars --no-first-run --incognito --disable-pinch --overscroll-history-navigation=0 http://127.0.0.1:PUERTO/
kill "$LABWC_PID"
"""
# Sin menús ni atajos de teclado: desde la app no se sale
LABWC_XML = """<?xml version="1.0"?>
<labwc_config>
  <keyboard><keybind key="W-F12"><action name="None"/></keybind></keyboard>
  <mouse><context name="Root"><mousebind button="W-Middle" action="Press"><action name="None"/></mousebind></context></mouse>
</labwc_config>
"""
UNIDAD_TXT = """[Unit]
Description=Pantalla táctil del controlador
After=nebulizador.service systemd-user-sessions.service getty@tty1.service
Conflicts=getty@tty1.service
StartLimitIntervalSec=0
[Service]
User=panel
PAMName=login
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
StandardInput=tty
ExecStart=/opt/nebulizador/panel.sh cage
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
"""
# Logo fijo mientras carga el sistema: 480x320 en gris, comprimido
LOGO = zlib.decompress(base64.b64decode(
    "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"))
LOGO_PY = r"""# Pinta el logo en las pantallas del equipo desde que aparecen hasta que se abre la app
import fcntl, glob, struct, time
W, H, FONDO = 480, 320, (5, 82, 150)
gris = open("/opt/nebulizador/logo.bin", "rb").read()


def imagen(ancho, alto, linea, bits):
    if bits not in (16, 32):
        raise ValueError("formato")
    def punto(v):
        r, g, b = (f + (255 - f) * v // 255 for f in FONDO)
        return struct.pack("<H", r >> 3 << 11 | g >> 2 << 5 | b >> 3) if bits == 16 else bytes((b, g, r, 255))
    c, n = [punto(v) for v in range(256)], bits // 8
    e = max(1, min(ancho // W, alto // H))
    x0, y0 = (ancho - W * e) // 2, (alto - H * e) // 2
    vacia = (c[0] * ancho).ljust(linea, bytes(1))
    filas = []
    for y in range(H):
        f = b"".join(c[v] * e for v in gris[y * W:y * W + W])
        f = c[0] * x0 + f + c[0] * (ancho - x0 - W * e) if x0 >= 0 else f[-x0 * n:(-x0 + ancho) * n]
        filas += [f.ljust(linea, bytes(1))] * e
    if y0 < 0:
        return b"".join(filas[-y0:-y0 + alto])
    return vacia * y0 + b"".join(filas) + vacia * (alto - y0 - len(filas))


def lee(fb, que):
    with open("/sys/class/graphics/" + fb + "/" + que) as f:
        return f.read().strip()


def main():
    hechas, fin = {}, time.monotonic() + 45
    while time.monotonic() < fin:
        for d in glob.glob("/dev/fb[0-9]*"):
            try:
                fb = d[5:]
                medida = lee(fb, "virtual_size"), lee(fb, "stride"), lee(fb, "bits_per_pixel")
                nueva = hechas.get(d, (None,))[0] != medida
                with open(d, "r+b", buffering=0) as f:
                    if nueva:
                        v = bytearray(160)
                        fcntl.ioctl(f, 0x4600, v)                  # medidas en uso
                        ancho, alto = struct.unpack_from("2I", v)
                        hechas[d] = medida, imagen(ancho, alto, int(medida[1]), int(medida[2]))
                        struct.pack_into("I", v, 84, 128)          # enciende la pantalla aunque nadie la use
                        try:
                            fcntl.ioctl(f, 0x4601, v)
                        except OSError:
                            pass
                    f.write(hechas[d][1])
            except (OSError, ValueError, struct.error):
                pass
        time.sleep(1)


if __name__ == "__main__":
    main()
"""
LOGO_TXT = """[Unit]
Description=Logo mientras carga el equipo
DefaultDependencies=no
RequiresMountsFor=/opt/nebulizador
Conflicts=shutdown.target
Before=shutdown.target
[Service]
ExecStart=/usr/bin/python3 -E -S /opt/nebulizador/logo.py
[Install]
WantedBy=sysinit.target
"""
CALLADO = ("quiet", "loglevel=3", "logo.nologo", "vt.global_cursor_default=0", "plymouth.enable=0")   # sin letras al arrancar
log = logging.getLogger("ayudante")
cerrojo = threading.Lock()


def orden(*a, espera=20, falla=True):
    r = subprocess.run(a, capture_output=True, text=True, timeout=espera + 10, env={**os.environ, "LC_ALL": "C.UTF-8"})
    if falla and r.returncode:
        raise OSError((r.stderr or r.stdout).strip()[:200] or "orden fallida")
    return r.stdout


def nm(*a, **k):
    if not shutil.which("nmcli"):
        raise ValueError("Este sistema no usa NetworkManager: configura el wifi desde el escritorio")
    return orden("nmcli", *a, **k)


def campos(linea, n):
    """Separa una línea de nmcli -t, que escapa los dos puntos con una barra."""
    p = re.split(r"(?<!\\):", linea, maxsplit=n - 1)
    return [re.sub(r"\\(.)", r"\1", x) for x in p]


def tarjeta():
    for l in nm("-t", "-f", "DEVICE,TYPE", "device").splitlines():
        d, t = campos(l, 2)
        if t == "wifi":
            return d
    raise ValueError("No encuentro la tarjeta wifi")


def red():
    r = {"modo": "sin red", "nombre": "", "ip": "", "clave": ""}
    try:
        activas = [campos(l, 3) for l in nm("-t", "-f", "TYPE,DEVICE,NAME", "connection", "show", "--active").splitlines()]
    except (ValueError, OSError, subprocess.TimeoutExpired):
        activas = []
    dirs = {i["ifname"]: a["local"] for i in json.loads(orden("ip", "-j", "-4", "addr", "show", "scope", "global") or "[]")
            for a in i.get("addr_info", []) if "local" in a}
    if any(n == AP for _, _, n in activas):
        t = nm("-s", "-g", "802-11-wireless.ssid,802-11-wireless-security.psk", "connection", "show", AP).splitlines()
        dev = next(d for _, d, n in activas if n == AP)
        r.update(modo="propia", nombre=campos(t[0], 1)[0], clave=campos(t[1], 1)[0], ip=dirs.get(dev, ""))
        return r
    rutas = json.loads(orden("ip", "-j", "-4", "route", "show", "default") or "[]")
    dev = next((x["dev"] for x in rutas if x.get("dev") in dirs), next(iter(dirs), None))
    if dev:
        r.update(modo="cable", ip=dirs[dev])
        for t, d, n in activas:
            if d == dev and "wireless" in t:
                r.update(modo="wifi", nombre=n)
    return r


def poca_corriente():
    try:
        return bool(int(orden("vcgencmd", "get_throttled").split("=")[1], 16) & 0x10001)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def lista():
    v = {}
    for l in nm("-t", "-f", "SIGNAL,SECURITY,SSID", "device", "wifi", "list", "--rescan", "yes", espera=25).splitlines():
        s, seg, n = campos(l, 3)
        if n and (n not in v or int(s) > v[n]["senal"]):
            v[n] = {"nombre": n, "senal": int(s), "abierta": seg in ("", "--")}
    return sorted(v.values(), key=lambda x: -x["senal"])[:20]


def hay_ap():
    return AP in [campos(l, 1)[0] for l in nm("-t", "-f", "NAME", "connection", "show").splitlines()]


def conecta(nombre, clave):
    if not isinstance(nombre, str) or not 1 <= len(nombre.encode()) <= 32 or not isinstance(clave, str):
        raise ValueError("Nombre de red no válido")
    if clave and not 8 <= len(clave) <= 64:
        raise ValueError("La contraseña del wifi tiene al menos 8 caracteres")
    d, propia = tarjeta(), red()["modo"] == "propia"
    if propia:
        nm("connection", "down", AP, falla=False)
        time.sleep(3)
    vistas = {x["nombre"] for x in lista()}
    a = ["-w", "40", "device", "wifi", "connect", nombre] + (["password", clave] if clave else []) + ["ifname", d]
    try:
        nm(*a, *([] if nombre in vistas else ["hidden", "yes"]), espera=45)
    except (OSError, subprocess.TimeoutExpired):
        if propia:
            nm("connection", "up", AP, espera=30, falla=False)
        raise ValueError("No se pudo conectar. Revisa el nombre y la contraseña.")
    if hay_ap():
        nm("connection", "modify", AP, "connection.autoconnect", "no", falla=False)


def propia():
    d = tarjeta()
    if not hay_ap():
        clave = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
        nm("connection", "add", "type", "wifi", "ifname", d, "con-name", AP, "autoconnect", "no",
           "ssid", "DripFresh-" + secrets.token_hex(2).upper(), "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
           "ipv4.method", "shared", "ipv6.method", "disabled", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.proto", "rsn",
           "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp", "wifi-sec.psk", clave)
    nm("connection", "modify", AP, "connection.autoconnect", "yes", "connection.autoconnect-priority", "50")
    try:
        nm("-w", "30", "connection", "up", AP, espera=35)
    except (OSError, subprocess.TimeoutExpired):
        nm("connection", "modify", AP, "connection.autoconnect", "no", falla=False)
        raise ValueError("No se pudo crear la red propia")


def numero(v):
    return tuple(int(x) for x in v.split("."))


def version_de(codigo):
    m = re.search(rb'^VERSION = "(\d+\.\d+\.\d+)"$', codigo, re.M)
    if not m:
        raise ValueError("El archivo no es una actualización válida")
    return m[1].decode()


def abre_paquete(datos):
    """Comprueba el zip entero antes de tocar nada y devuelve los ficheros que se instalan."""
    try:
        z = zipfile.ZipFile(io.BytesIO(datos))
        v = {}
        for i in z.infolist():
            n = i.filename
            if n == "nebula/":
                continue
            if not n.startswith("nebula/") or n[7:] not in FICHEROS | OTROS or i.file_size > 2_000_000:
                raise ValueError("El archivo no es una actualización válida")
            if n[7:] in FICHEROS:
                v[n[7:]] = z.read(i)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise ValueError("El archivo está dañado o no es un zip")
    if set(v) != FICHEROS:
        raise ValueError("A la actualización le faltan ficheros")
    for n in ("controlador.py", "ayudante.py"):
        try:
            compile(v[n], n, "exec")
        except (SyntaxError, ValueError):
            raise ValueError("La actualización tiene errores")
    return version_de(v["controlador.py"]), v


def responde(version, plazo=60):
    fin = time.monotonic() + plazo
    while time.monotonic() < fin:
        try:
            if estado_local()["version"] == version:
                return True
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(1)
    return False


def pon(ficheros):
    for n, d in ficheros.items():
        t = APP / (n + ".nuevo")
        with open(t, "wb") as f:
            f.write(d)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(t, 0o644)
        os.replace(t, APP / n)


def estado_local():
    c = json.loads(CONFIG.read_text(encoding="utf-8"))
    with urllib.request.urlopen(f"http://127.0.0.1:{c.get('puerto', 8080)}/api/estado", timeout=5) as r:
        return json.load(r)


def baja(url):
    if not url.startswith("https://"):
        raise ValueError("La dirección de actualizaciones debe ser https")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "DripFresh"}), timeout=20) as r:
        if not r.geturl().startswith("https://"):
            raise ValueError("Descarga no segura")
        d = r.read(MAXIMO + 1)
    if len(d) > MAXIMO:
        raise ValueError("Descarga demasiado grande")
    return d


def busca():
    """Mira en internet si hay versión nueva y la instala. Devuelve la versión que se instala, o None."""
    url = json.loads(CONFIG.read_text(encoding="utf-8")).get("actualizaciones", "")
    if not url:
        raise ValueError("Este equipo no tiene dirección de actualizaciones")
    try:
        m = json.loads(baja(url))
        version, zipurl, suma = m["version"], m["zip"], m["sha256"]
        if numero(version) <= numero(version_de((APP / "controlador.py").read_bytes())):
            return None
        datos = baja(zipurl)
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as e:
        log.warning("Búsqueda de versiones: %s", e)
        raise ValueError("No se pudo consultar. Revisa la conexión a internet.")
    if hashlib.sha256(datos).hexdigest() != suma:
        raise ValueError("La descarga ha llegado dañada")
    return instala(datos)


def toca_buscar():
    try:
        return abs(time.time() - ULTIMA.stat().st_mtime) >= CADA
    except OSError:
        return True


def vigila_versiones():
    """Busca sola cada 15 días, aunque se reinicie entre medias. Nunca se instala con la bomba en marcha ni en Siempre encendido."""
    time.sleep(120)
    while True:
        try:
            c = json.loads(CONFIG.read_text(encoding="utf-8"))
            if toca_buscar() and c.get("actualizaciones") and c.get("actualizar_solo", True):
                e = estado_local()
                if not e["bomba"] and e["ajustes"]["marcha"] != "fijo" and cerrojo.acquire(blocking=False):
                    try:
                        busca()
                        escribe(ULTIMA, "")
                    finally:
                        cerrojo.release()
        except Exception as e:  # sin internet o sin controlador: se vuelve a intentar
            log.warning("Actualización automática: %s", e)
            time.sleep(600)
        time.sleep(60)


def actualiza():
    f = os.open(NUEVA, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(f, "rb") as h:
        return instala(h.read(MAXIMO + 1))


def instala(datos):
    version, v = abre_paquete(datos)
    vieja = version_de((APP / "controlador.py").read_bytes())
    if numero(version) <= numero(vieja):
        raise ValueError(f"Ya tienes la {vieja}. El archivo es la {version}.")
    antes = {n: (APP / n).read_bytes() for n in FICHEROS}

    def cambia():
        with cerrojo:
            time.sleep(1)   # deja salir la respuesta antes de reiniciar el controlador
            try:
                pon(v)
                orden("systemctl", "restart", "nebulizador", espera=30, falla=False)
                bien = responde(version)
            except (OSError, subprocess.TimeoutExpired):
                bien = False
            if not bien:
                log.error("La versión %s no arranca: vuelvo a la %s", version, vieja)
                pon(antes)
                orden("systemctl", "reset-failed", "nebulizador", falla=False)
                orden("systemctl", "restart", "nebulizador", espera=30, falla=False)
                return
            log.info("Actualizado de %s a %s", vieja, version)
            orden("systemctl", "--no-block", "restart", "nebulizador-ayudante", falla=False)
    threading.Thread(target=cambia).start()
    return version


def energia(accion):
    if accion not in ("apagar", "reiniciar"):
        raise ValueError("acción")
    o = "poweroff" if accion == "apagar" else "reboot"
    threading.Timer(1.5, lambda: orden("systemctl", o, falla=False)).start()


def pantalla():
    try:
        return json.loads(PANTALLA.read_text())
    except (OSError, ValueError):
        return {"modo": "abierta"}


def pon_pantalla(modo, **mas):
    escribe(PANTALLA, json.dumps({**mas, "modo": modo, "version": version_de((APP / "controlador.py").read_bytes())}))


def escribe(ruta, texto, permisos=0o644):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    t = ruta.with_name(ruta.name + ".nuevo")
    with open(t, "w", encoding="utf-8") as f:
        f.write(texto)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(t, permisos)
    os.replace(t, ruta)


def pon_politicas(puerto):
    """El navegador del equipo solo puede abrir la app."""
    for p in POLITICAS:
        escribe(p, json.dumps({"URLBlocklist": ["*"], "URLAllowlist": [f"http://127.0.0.1:{puerto}"], "DeveloperToolsAvailability": 2,
                               "PrintingEnabled": False, "DownloadRestrictions": 3, "TranslateEnabled": False}))


def puerto_app():
    return json.loads(CONFIG.read_text(encoding="utf-8")).get("puerto", 8080)


def instala_paquete(nombre):
    if shutil.which(nombre):
        return
    # Fuera de este servicio, para que instalar paquetes no herede sus límites
    base = ["systemd-run", "--wait", "--collect", "--quiet", "-E", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-o", "DPkg::Lock::Timeout=600"]
    orden("systemd-run", "--wait", "--collect", "--quiet", "dpkg", "--configure", "-a", espera=900, falla=False)   # por si se fue la luz a medias
    orden(*base, "update", espera=900, falla=False)
    orden(*base, "install", "-y", nombre, espera=1800)
    if not shutil.which(nombre):
        raise OSError(nombre + " no se ha instalado")


def png(gris, ancho, alto):
    """El logo en blanco sobre el azul de la marca."""
    paleta = b"".join(bytes(f + (255 - f) * v // 255 for f in (5, 82, 150)) for v in range(256))
    trozo = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    filas = b"".join(b"\0" + gris[y * ancho:(y + 1) * ancho] for y in range(alto))
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">2I5B", ancho, alto, 8, 3, 0, 0, 0)) + trozo(b"PLTE", paleta)
            + trozo(b"IDAT", zlib.compress(filas)) + trozo(b"IEND", b""))


def pon_logo():
    """Logo fijo durante la carga. Es un adorno: si algo falla, el equipo arranca igual."""
    try:
        for n, d in (("logo.bin", LOGO), ("logo.png", png(LOGO, 480, 320))):
            t = APP / (n + ".nuevo")
            t.write_bytes(d)
            os.chmod(t, 0o644)
            os.replace(t, APP / n)
        escribe(APP / "logo.py", LOGO_PY)
        escribe(UNIDAD_LOGO, LOGO_TXT)
        orden("systemctl", "daemon-reload")
        orden("systemctl", "enable", "nebulizador-logo")
        f = arranque_txt().with_name("cmdline.txt")
        t = f.read_text(encoding="utf-8")
        nueva = linea_callada(t)
        if nueva != t:
            copia = f.with_name("cmdline-antes-de-dripfresh.txt")
            if not copia.exists():
                escribe(copia, t, 0o755)
            escribe(f, nueva, 0o755)
            os.sync()
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        log.warning("Logo de carga: %s", e)
    if tipo_pantalla() == "pines":
        try:
            instala_paquete("swaybg")
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("Sin swaybg no hay logo mientras se abre el navegador: %s", e)


def linea_callada(t):
    """Añade lo que falte a la línea de arranque. Tiene que seguir siendo una sola línea."""
    p = t.split()
    if "root=" not in t or len(t.strip().splitlines()) != 1:
        raise ValueError("línea de arranque desconocida")
    falta = [c for c in CALLADO if c not in p and not ("=" in c and any(x.startswith(c.split("=")[0] + "=") for x in p))]
    return " ".join(p + falta) + "\n" if falta else t


def cierra_pantalla():
    """Deja el equipo listo para arrancar solo con la app. Se nota al reiniciar."""
    instala_paquete("cage")
    navegador = next((n for n in map(shutil.which, ("chromium", "chromium-browser", "/snap/bin/chromium")) if n), None)
    if not navegador:
        raise OSError("falta el navegador")
    puerto = puerto_app()
    escribe(APP / "panel.sh", PANEL_SH.replace("PUERTO", str(puerto)).replace("NAVEGADOR", navegador), 0o755)
    escribe(APP / "labwc/rc.xml", LABWC_XML)
    d = APP / "labwc/vacio/cursors"
    d.mkdir(parents=True, exist_ok=True)
    for n in ("default", "left_ptr", "pointer", "hand2", "text", "xterm"):
        (d / n).write_bytes(CURSOR)
    escribe(UNIDAD, UNIDAD_TXT)
    pon_logo()
    escribe(SIN_CONSOLAS, "[Login]\nNAutoVTs=0\nReserveVT=0\n")
    AUTOARRANQUE.unlink(missing_ok=True)
    orden("systemctl", "daemon-reload")
    orden("systemctl", "disable", "getty@tty1.service", falla=False)
    orden("systemctl", "enable", "nebulizador-panel")
    orden("systemctl", "set-default", "multi-user.target")


def abre_escritorio():
    """En el próximo arranque sale el escritorio normal."""
    for p in (*POLITICAS, SIN_CONSOLAS):
        p.unlink(missing_ok=True)
    orden("systemctl", "disable", "nebulizador-panel", falla=False)
    orden("systemctl", "enable", "getty@tty1.service", falla=False)
    orden("systemctl", "set-default", "graphical.target")


def reinicia_en_reposo():
    """Reinicia solo cuando la bomba está parada y no está en Siempre encendido."""
    while True:
        try:
            e = estado_local()
            if not e["bomba"] and e["ajustes"]["marcha"] != "fijo" and cerrojo.acquire(blocking=False):
                try:
                    orden("systemctl", "reboot", falla=False)
                    time.sleep(60)
                finally:
                    cerrojo.release()
                return
        except (OSError, ValueError, KeyError) as e:
            log.warning("Espero para reiniciar: %s", e)
        time.sleep(5)


def app_a_la_vista(plazo):
    """La app de la pantalla consulta el estado sin parar: si lo hace, es que se está viendo."""
    fin = time.monotonic() + plazo
    while time.monotonic() < fin:
        try:
            v = estado_local().get("pantalla")
            if v is not None and v < 15:
                return True
        except (OSError, ValueError):
            pass
        time.sleep(3)
    return False


def cuida_pantalla():
    p = pantalla()
    modo = p.get("modo")
    actual = version_de((APP / "controlador.py").read_bytes())
    if modo == "tecnico":      # el modo técnico dura hasta el siguiente reinicio
        cierra_pantalla()
        pon_pantalla("cerrada")
        return
    if modo == "abierta" or (modo == "fallo" and p.get("version") != actual):
        cierra_pantalla()
        pon_pantalla("probando")
        log.info("Pantalla cerrada preparada: reinicio")
        return reinicia_en_reposo()
    if modo == "fallo":
        return
    pon_politicas(puerto_app())
    if modo == "cerrada" and p.get("version") != actual:   # la versión nueva puede traer otro arranque de pantalla
        antes = [f.read_text() if f.exists() else "" for f in (APP / "panel.sh", UNIDAD)]
        cierra_pantalla()
        if antes == [f.read_text() for f in (APP / "panel.sh", UNIDAD)]:
            pon_pantalla("cerrada")   # nada nuevo: la pantalla ni parpadea
        else:
            pon_pantalla("probando")
            modo = "probando"
            orden("systemctl", "restart", "nebulizador-panel", espera=60, falla=False)
    if modo == "probando":
        if p.get("modo") == "probando" and not p.get("reintento") and orden("systemctl", "is-active", "graphical.target", falla=False).strip() == "active":
            # Se actualizó justo antes de reiniciar: sigue el escritorio, así que falta ese reinicio
            pon_pantalla("probando", reintento=True)
            return reinicia_en_reposo()
        if not app_a_la_vista(420):
            log.error("La pantalla cerrada no arranca")
            if not ESCRITORIO.exists():
                return
            abre_escritorio()
            escribe(AUTOARRANQUE, "[Desktop Entry]\nType=Application\nName=Drip&Fresh\nExec=/opt/nebulizador/panel.sh\n")
            pon_pantalla("fallo")
            return reinicia_en_reposo()
        pon_pantalla("cerrada")
    while True:                # si la app se cierra o se cuelga, se vuelve a abrir
        if not app_a_la_vista(180):
            log.warning("La app no responde: la abro de nuevo")
            orden("systemctl", "restart", "nebulizador-panel", espera=60, falla=False)
        time.sleep(20)


def vigila_pantalla():
    time.sleep(5)
    while True:
        try:
            return cuida_pantalla()
        except Exception as e:  # por ejemplo, sin internet para instalar: se reintenta
            log.warning("Pantalla: %s", e)
        time.sleep(300)


def tecnico():
    if not ESCRITORIO.exists():
        raise ValueError("Este equipo no tiene escritorio")
    if pantalla().get("modo") != "cerrada":
        raise ValueError("La pantalla no está cerrada todavía")
    abre_escritorio()
    pon_pantalla("tecnico")
    energia("reiniciar")


def arranque_txt():
    for p in (Path("/boot/firmware/config.txt"), Path("/boot/config.txt")):
        if p.is_file():
            return p
    raise ValueError("Esta placa no admite la pantalla de pines")


def tipo_pantalla():
    try:
        return "pines" if INI in arranque_txt().read_text(encoding="utf-8", errors="replace") else "hdmi"
    except (OSError, ValueError):
        return "hdmi"


def elige_pantalla(tipo):
    """Cambia entre la pantalla HDMI o de cable plano y la de 3,5" de los pines. Termina apagando, para poder cambiarla."""
    if tipo not in ("hdmi", "pines"):
        raise ValueError("pantalla")
    f = arranque_txt()
    if tipo == "pines":
        if not (f.parent / "overlays/piscreen.dtbo").is_file():
            raise ValueError("Este sistema no trae el controlador de esa pantalla")
        if pantalla().get("modo") not in ("cerrada", "probando"):
            raise ValueError("Espera a que el equipo arranque directamente en la app")

    def cambia():
        with cerrojo:
            try:
                if tipo == "pines":
                    for n in ("wlr-randr", "labwc", "swaybg"):
                        try:
                            instala_paquete(n)
                        except (OSError, subprocess.TimeoutExpired) as e:
                            log.warning("Sin %s la pantalla irá más lenta: %s", n, e)
                t = f.read_text(encoding="utf-8")
                copia = f.with_name("config-antes-de-dripfresh.txt")
                if not copia.exists():
                    escribe(copia, t, 0o755)
                t = re.sub(r"\n*" + re.escape(INI) + r".*?" + re.escape(FIN) + r"\n?", "\n", t, flags=re.S)
                if tipo == "pines":
                    t = t.rstrip("\n") + f"\n\n{INI}\n[all]\ndtparam=spi=on\ndtoverlay=piscreen,drm,speed=48000000,rotate=0\n{FIN}\n"
                escribe(f, t, 0o755)   # la partición de arranque es FAT y no admite otros permisos
                os.sync()
            except (OSError, UnicodeError):
                log.exception("No se pudo cambiar la pantalla")
                return
            energia("apagar")
    threading.Thread(target=cambia).start()


def panel_tactil():
    for n in sorted(Path("/sys/class/input").glob("event*/device/name")):
        if "ADS7846" in n.read_text():
            return "/dev/input/" + n.parts[4]
    return None


def tactil():
    if tipo_pantalla() != "pines" or not panel_tactil():
        return None
    return "bien" if REGLA_TACTIL.exists() else "falta"


def toque(plazo=45):
    """Espera un toque y devuelve su posición en bruto, de 0 a 1, sin ningún ajuste aplicado."""
    d = panel_tactil()
    if not d:
        raise ValueError("No encuentro el táctil. Revisa que la pantalla esté bien metida en los pines.")
    f = os.open(d, os.O_RDONLY | os.O_NONBLOCK)
    try:
        lim = []
        for eje in (0, 1):
            b = bytearray(24)
            fcntl.ioctl(f, 0x80184540 + eje, b)          # EVIOCGABS
            _, lo, hi, *_ = struct.unpack("6i", b)
            lim.append((lo, max(1, hi - lo)))
        fcntl.ioctl(f, 0x40044590, 1)                    # EVIOCGRAB: el toque no llega a la app
        return lee_toque(f, lim, time.monotonic() + plazo)
    finally:
        os.close(f)


def lee_toque(f, lim, fin):
    tam, pos, vistos, pulsado = struct.calcsize("llHHi"), [None, None], [], False
    while time.monotonic() < fin:
        if not select.select([f], [], [], 0.5)[0]:
            continue
        datos = os.read(f, tam * 64)
        for i in range(0, len(datos) - tam + 1, tam):
            _, _, tipo, cod, v = struct.unpack_from("llHHi", datos, i)
            if tipo == 3 and cod in (0, 1):
                pos[cod] = v
            elif tipo == 1 and cod == 330:
                if v:
                    pulsado, vistos = True, []
                elif pulsado:
                    pulsado = False
                    if len(vistos) >= 3:                 # menos es un roce
                        return [(sorted(p[e] for p in vistos)[len(vistos) // 2] - lim[e][0]) / lim[e][1] for e in (0, 1)]
            elif tipo == 0 and pulsado and None not in pos:
                vistos.append(tuple(pos))
    raise ValueError("No he notado ningún toque")


def ajuste(puntos):
    """Matriz que lleva el toque en bruto a la pantalla, por mínimos cuadrados. puntos: [x, y, bruto_x, bruto_y]"""
    if not isinstance(puntos, list) or not 4 <= len(puntos) <= 20:
        raise ValueError("puntos")
    P = [[float(v) for v in p] for p in puntos]
    if any(len(p) != 4 or not all(-1 <= v <= 2 for v in p) for p in P):
        raise ValueError("puntos")
    F = [(p[2], p[3], 1.0) for p in P]
    M = [[sum(f[i] * f[j] for f in F) for j in range(3)] for i in range(3)]
    det = lambda m: (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                     + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    D, r = det(M), []
    if abs(D) < 1e-3:
        raise ValueError("Los toques no cuadran. Repite el ajuste.")
    for e in (0, 1):
        b = [sum(f[i] * p[e] for f, p in zip(F, P)) for i in range(3)]
        r += [det([[b[i] if k == j else M[i][k] for k in range(3)] for i in range(3)]) / D for j in range(3)]
    for f, p in zip(F, P):
        if any(abs(sum(r[3 * e + k] * f[k] for k in range(3)) - p[e]) > 0.05 for e in (0, 1)):
            raise ValueError("Los toques no cuadran. Repite el ajuste.")
    return r


def calibra(puntos):
    m = " ".join(f"{v:.5f}" for v in ajuste(puntos))
    escribe(REGLA_TACTIL, 'ACTION!="remove", SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="ADS7846 Touchscreen", ENV{LIBINPUT_CALIBRATION_MATRIX}="' + m + '"\n')
    REGLA_VIEJA.unlink(missing_ok=True)
    orden("udevadm", "control", "--reload")
    orden("udevadm", "trigger", "--action=change", "--settle", "--subsystem-match=input", falla=False)
    # El ajuste se lee al abrir la pantalla
    threading.Timer(1, lambda: orden("systemctl", "restart", "nebulizador-panel", espera=60, falla=False)).start()


def atiende(d):
    c = d.get("orden")
    if c == "red":
        return {**red(), "poca_corriente": poca_corriente(), "pantalla": tipo_pantalla(), "tactil": tactil()}
    if c == "energia":
        return energia(d.get("accion"))
    if c == "toque":
        return toque()
    if not cerrojo.acquire(blocking=False):
        raise ValueError("Hay otro cambio en marcha. Espera un momento.")
    try:
        if c == "lista":
            return lista()
        if c == "conecta":
            return conecta(d.get("nombre"), d.get("clave", ""))
        if c == "propia":
            return propia()
        if c == "actualiza":
            return actualiza()
        if c == "busca":
            return busca()
        if c == "tecnico":
            return tecnico()
        if c == "pantalla":
            return elige_pantalla(d.get("tipo"))
        if c == "calibra":
            return calibra(d.get("puntos"))
    finally:
        cerrojo.release()
    raise ValueError("orden desconocida")


def cliente(s):
    with s:
        try:
            s.settimeout(10)
            b = b""
            while not b.endswith(b"\n") and len(b) < 5000:
                x = s.recv(5000)
                if not x:
                    break
                b += x
            r = {"ok": atiende(json.loads(b))}
        except (ValueError, TypeError, AttributeError) as e:
            r = {"error": str(e)}
        except Exception as e:  # una orden fallida no debe tumbar el ayudante
            log.exception("Orden fallida")
            r = {"error": "No se pudo hacer: " + type(e).__name__}
        try:
            s.sendall(json.dumps(r).encode())
        except OSError:
            pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    vieja = os.umask(0o177)
    s.bind(SOCKET)
    os.umask(vieja)
    os.chown(SOCKET, 0, grp.getgrnam("nebulizador").gr_gid)
    os.chmod(SOCKET, 0o660)
    s.listen(5)
    threading.Thread(target=vigila_versiones, daemon=True).start()
    threading.Thread(target=vigila_pantalla, daemon=True).start()
    while True:
        c, _ = s.accept()
        threading.Thread(target=cliente, args=(c,), daemon=True).start()


if __name__ == "__main__":
    if sys.argv[1:] == ["cerrar"]:   # lo usa el instalador
        cierra_pantalla()
        if pantalla().get("modo") != "cerrada":
            pon_pantalla("probando")
    else:
        main()
