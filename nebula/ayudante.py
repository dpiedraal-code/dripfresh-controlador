#!/usr/bin/env python3
"""Tareas que exigen permisos de administrador: wifi, apagar y actualizar.
Atiende solo órdenes fijas del controlador por un socket local."""
import grp, hashlib, io, json, logging, os, re, secrets, shutil, socket, subprocess, threading, time, urllib.request, zipfile
from pathlib import Path

SOCKET = "/run/nebulizador-ayudante.sock"
APP = Path("/opt/nebulizador")
NUEVA = Path("/var/lib/nebulizador/nueva.zip")
AP = "dripfresh-ap"
CONFIG = Path("/etc/nebulizador/config.json")
MAXIMO = 3_000_000
FICHEROS = {"controlador.py", "ayudante.py", "index.html"}          # lo que se instala
OTROS = {"instalar.sh", "config.ejemplo.json", "LEEME.md", "PROBAR-EN-WINDOWS.bat", "SIMULADOR.html", "logo.png"}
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


def vigila_versiones():
    """Busca sola al encender y cada 6 horas. Nunca se instala con la bomba en marcha ni en Siempre encendido."""
    time.sleep(120)
    proxima = 0
    while True:
        try:
            c = json.loads(CONFIG.read_text(encoding="utf-8"))
            if time.monotonic() >= proxima and c.get("actualizaciones") and c.get("actualizar_solo", True):
                e = estado_local()
                if not e["bomba"] and e["ajustes"]["marcha"] != "fijo" and cerrojo.acquire(blocking=False):
                    try:
                        proxima = time.monotonic() + 6 * 3600
                        busca()
                    finally:
                        cerrojo.release()
        except Exception as e:  # sin internet o sin controlador: se vuelve a intentar
            log.warning("Actualización automática: %s", e)
        time.sleep(20)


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


def atiende(d):
    c = d.get("orden")
    if c == "red":
        return {**red(), "poca_corriente": poca_corriente()}
    if c == "energia":
        return energia(d.get("accion"))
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
    while True:
        c, _ = s.accept()
        threading.Thread(target=cliente, args=(c,), daemon=True).start()


if __name__ == "__main__":
    main()
