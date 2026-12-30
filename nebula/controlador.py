#!/usr/bin/env python3
"""Controlador de nebulización para Raspberry Pi. Solo usa la biblioteca estándar;
gpiozero, serial y smbus se cargan únicamente si la configuración los necesita."""
import argparse, base64, copy, glob, hmac, json, logging, math, os, secrets, signal, socket, struct, threading, time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "0.6.4"
DESCARGA = 5          # segundos que abre la válvula de descarga en cada paro
TOPE = 600            # segundos: límite de cada arranque temporizado o a mano
AQUI = Path(__file__).resolve().parent
# Animación de arranque: va dentro de index.html y solo se ve en la pantalla del equipo, al encenderlo
PELI = b"<!--PELI "
ANIMACION = b"""<div id="arr" style="position:fixed;inset:0;z-index:7;background:#055296;transition:opacity .7s"><video muted playsinline style="display:block;width:100%;height:100%;object-fit:cover"></video></div><script>
(()=>{const a=document.getElementById('arr'),v=a.firstChild,fin=()=>{a.style.opacity=0;setTimeout(()=>a.remove(),800)};a.onclick=()=>a.remove();v.onended=v.onerror=fin;setTimeout(fin,20000);
addEventListener('DOMContentLoaded',()=>{document.getElementById('app').append(a);fetch('/arranque.webm').then(r=>r.ok?r.blob():Promise.reject()).then(b=>{v.src=URL.createObjectURL(b);return v.play()}).catch(()=>a.remove())})})()</script>"""
log = logging.getLogger("nebulizador")

CONFIG = {"marca": "Drip&Fresh", "color": "#055296", "logo": "/etc/nebulizador/logo.png", "puerto": 8080, "pin": "",
          # "nivel": "alto" = el relé se activa con 3,3 V en la señal (puentes en HIGH); "bajo" = con 0 V
          "rele": {"tipo": "gpio", "gpio": 5, "nivel": "alto"},
          "valvula": {"tipo": "gpio", "gpio": 6, "nivel": "alto"},
          # Contacto auxiliar del relé térmico, entre el GPIO y masa. "abierto" = se cierra al saltar (97-98); "cerrado" = se abre (95-96)
          "termico": {"tipo": "gpio", "gpio": 13, "contacto": "abierto"},
          "sensor": {"tipo": "modbus", "puerto": "/dev/ttyUSB0", "baudios": 9600, "paridad": "N", "direccion": 1,
                     "funcion": 3, "registro_humedad": 0, "registro_temperatura": 1, "escala": 0.1,
                     "i2c_bus": 1, "i2c_direccion": 68,
                     "caduca": 15, "servidor": "", "puerto_mqtt": 1883, "usuario": "", "clave": "",
                     "tema": "application/+/device/+/event/up", "campo_humedad": "Hum_SHT", "campo_temperatura": "TempC_SHT"}}
AJUSTES = {"idioma": "es", "brillo": 100, "modo": "ambos", "marcha": "parado", "on": 30, "off": 120, "hs": 70, "hh": 3, "ts": 28, "th": 2, "hm": 85,
           "uh": True, "ut": True, "dias": [True] * 7,
           "franjas": [[600, 840, True], [960, 1140, True], [0, 60, False], [0, 60, False]]}
RANGO = {"on": (3, TOPE), "off": (3, 3600), "hs": (30, 95), "hh": (1, 5), "ts": (10, 45), "th": (1, 5), "hm": (35, 99), "brillo": (30, 100)}


def validar(nuevo, base):
    """Devuelve ajustes completos y válidos o lanza ValueError."""
    if not isinstance(nuevo, dict):
        raise ValueError("ajustes no válidos")
    a = copy.deepcopy(base)
    for k, v in nuevo.items():
        if k in RANGO:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(k)
            lo, hi = RANGO[k]
            a[k] = min(hi, max(lo, round(v) if k in ("on", "off") else round(v * 2) / 2))
        elif k in ("uh", "ut"):
            if not isinstance(v, bool):
                raise ValueError(k)
            a[k] = v
        elif k == "idioma":
            if v not in ("es", "en", "fr"):
                raise ValueError(k)
            a[k] = v
        elif k == "modo":
            if v not in ("ciclo", "ambos", "sensor"):
                raise ValueError(k)
            a[k] = v
        elif k == "marcha":
            if v not in ("parado", "auto", "fijo"):
                raise ValueError(k)
            a[k] = v
        elif k == "dias":
            if not (isinstance(v, list) and len(v) == 7 and all(isinstance(d, bool) for d in v)):
                raise ValueError(k)
            a[k] = list(v)
        elif k == "franjas":
            if not (isinstance(v, list) and 1 <= len(v) <= 12 and all(isinstance(f, list) and len(f) == 3 and type(f[0]) is int
                    and type(f[1]) is int and 0 <= f[0] < 1440 and 0 <= f[1] < 1440 and isinstance(f[2], bool) for f in v)):
                raise ValueError(k)
            if any(f[0] == f[1] and f[0] for f in v):
                raise ValueError("La franja empieza y acaba a la misma hora")
            a[k] = [list(f) for f in v]
        else:
            raise ValueError(k)
    if a["hm"] <= a["hs"]:
        a["hm"] = min(99, a["hs"] + 2)
    return a


def en_horario(a, dia, minuto):
    """Una franja que acaba antes de empezar cruza la medianoche y pertenece al día en que empieza. 00:00-00:00 es el día entero."""
    for ini, fin, activa in a["franjas"]:
        if not activa:
            continue
        if fin > ini:
            if a["dias"][dia] and ini <= minuto < fin:
                return True
        elif (a["dias"][dia] and minuto >= ini) or (a["dias"][dia - 1] and minuto < fin):
            return True
    return False


def recien_encendido():
    try:
        return float(Path("/proc/uptime").read_text().split()[0]) < 240
    except (OSError, ValueError):
        return False


class Motor:
    """Decide si la bomba debe estar en marcha. No toca hardware, así se puede probar entero."""

    def __init__(self, ajustes):
        self.a = ajustes
        self.bomba = False
        self.inicio = self.fin_pausa = self.fin_manual = self.fin_descarga = 0.0
        self.salto, self.termico = None, False   # hora del último salto del térmico sin revisar; si sigue saltado
        self.pide_h = self.pide_t = self.tope_h = False
        self.registro, self.nota = deque(maxlen=100), ""
        self.arranques, self.segundos, self.en_pausa = 0, 0.0, False

    def _arranca(self, t, hora, motivo):
        self.bomba, self.inicio, self.fin_descarga = True, t, 0
        self.arranques += 1
        self.registro.appendleft({"hora": hora, "motivo": motivo, "seg": 0})

    def _para(self, t):
        if self.bomba:
            d = t - self.inicio
            self.bomba, self.fin_pausa, self.fin_manual = False, t + self.a["off"], 0
            self.fin_descarga = t + DESCARGA
            self.segundos += d
            self.registro[0]["seg"] = round(d)

    def valvula(self, t):
        """La descarga se abre al parar la bomba y nunca coincide con ella en marcha."""
        return not self.bomba and t < self.fin_descarga

    def revisado(self):
        if self.termico:
            raise ValueError("El térmico sigue saltado. Rearma el térmico en el cuadro.")
        self.salto = None

    def cuenta(self, t):
        """[segundos que quedan, total] de lo que está haciendo, o None si no hay cuenta atrás."""
        a = self.a
        if a["marcha"] == "fijo":
            return None
        if self.bomba:
            total = min(TOPE, a["on"]) if self.fin_manual or a["modo"] != "sensor" else TOPE
            return [max(0, round((self.fin_manual or self.inicio + total) - t, 1)), total]
        if self.en_pausa and t < self.fin_pausa:
            return [round(self.fin_pausa - t, 1), a["off"]]
        return None

    def manual(self, t, hora, arrancar):
        self._para(t)
        if arrancar:
            self._arranca(t, hora, "a mano")
            self.fin_manual = t + min(TOPE, self.a["on"])

    def paso(self, t, hora, dia, minuto, reloj_ok, lectura, termico=False):
        """t: reloj monótono. lectura: (humedad, temperatura) o None si el sensor falla. Devuelve (bomba, aviso)."""
        a, self.en_pausa = self.a, False
        if lectura:
            hum, tem = lectura
            self.pide_h = a["uh"] and (hum <= a["hs"] - a["hh"] or (self.pide_h and hum < a["hs"]))
            self.pide_t = a["ut"] and (tem >= a["ts"] + a["th"] or (self.pide_t and tem > a["ts"]))
            self.tope_h = hum >= a["hm"] or (self.tope_h and hum > a["hm"] - 2)
        else:
            self.pide_h = self.pide_t = self.tope_h = False
        self.termico = termico
        if termico and not self.salto:
            self.salto = hora
            self._para(t)
            self.registro.appendleft({"hora": hora, "motivo": "salto del térmico", "seg": None})
        if self.salto:   # manda sobre todo lo demás, y no vuelve solo aunque se rearme
            self._para(t)
            return False, "Ha saltado el térmico de la bomba. Toca aquí."
        if a["marcha"] == "fijo":
            if not self.bomba:
                self._arranca(t, hora, "siempre encendido")
            return True, f"Siempre encendido. Lleva {seg(t - self.inicio)}."
        if self.bomba and t - self.inicio >= TOPE:
            self._para(t)
        if self.fin_manual:
            if t < self.fin_manual:
                return True, f"Nebulizando a mano. Quedan {seg(self.fin_manual - t)}."
            self._para(t)
        if a["marcha"] != "auto":
            self._para(t)
            return False, self.nota or "Parado. No arrancará hasta que lo actives."
        causa = None
        if not reloj_ok:
            causa = "La hora no es fiable: ponla en Equipo para poder funcionar."
        elif not en_horario(a, dia, minuto):
            causa = "Fuera de horario."
        elif a["modo"] != "ciclo" and not lectura:
            causa = "Fallo del sensor: bomba parada por seguridad."
        elif self.tope_h:
            causa = "Humedad máxima superada: esperando a que baje."
        elif a["modo"] != "ciclo" and not (self.pide_h or self.pide_t):
            causa = "En espera: el sensor no pide agua."
        if causa:
            self._para(t)
            return False, causa
        limite = TOPE if a["modo"] == "sensor" else a["on"]
        if self.bomba and t - self.inicio >= limite:
            self._para(t)
        if not self.bomba and t >= self.fin_pausa:
            self._arranca(t, hora, "temporizador" if a["modo"] == "ciclo" else "humedad y calor" if self.pide_h and self.pide_t
                          else "humedad baja" if self.pide_h else "calor")
        if self.bomba:
            r = seg(limite - (t - self.inicio))
            return True, f"Nebulizando. {'Para al llegar a lo deseado o en' if a['modo'] == 'sensor' else 'Quedan'} {r}."
        self.en_pausa = True
        return False, f"Tiempo apagado. Se enciende en {seg(self.fin_pausa - t)}."


def seg(s):
    s = max(0, math.ceil(s))
    return f"{s // 60} min {s % 60} s" if s >= 60 else f"{s} s"


# ---------- hardware ----------
def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return struct.pack("<H", c)


PUERTOS = ("/dev/ttyUSB*", "/dev/ttyACM*")


def puertos():
    return sorted(p for g in PUERTOS for p in glob.glob(g))


class SensorModbus:
    def __init__(self, c, espera=0.5):
        import serial
        self.c = c
        p = c["puerto"]
        if not os.path.exists(p):   # el número del USB puede cambiar al desenchufarlo
            p = (puertos() or [p])[0]
        self.s = serial.Serial(p, c["baudios"], parity=c["paridad"], timeout=espera, write_timeout=0.5)

    def cierra(self):
        self.s.close()

    def vive(self):
        """Hay alguien en esa dirección si contesta algo con el control correcto, aunque sea un error."""
        c = self.c
        p = struct.pack(">BBHH", c["direccion"], c["funcion"], 0, 1)
        self.s.reset_input_buffer()
        self.s.write(p + crc16(p))
        r = self.s.read(5)
        if not r:
            return False
        if len(r) == 5 and r[0] == c["direccion"] and r[1] == c["funcion"] | 0x80:
            return crc16(r[:3]) == r[3:]
        r += self.s.read(2)
        return len(r) == 7 and r[:3] == bytes((c["direccion"], c["funcion"], 2)) and crc16(r[:5]) == r[5:]

    def crudo(self, n):
        try:
            return round(self._reg(n) / self.c["escala"])
        except OSError:
            return None

    def _reg(self, n):
        c = self.c
        p = struct.pack(">BBHH", c["direccion"], c["funcion"], n, 1)
        self.s.reset_input_buffer()
        self.s.write(p + crc16(p))
        r = self.s.read(7)
        if len(r) != 7 or r[:3] != bytes((c["direccion"], c["funcion"], 2)) or crc16(r[:5]) != r[5:]:
            raise OSError("respuesta Modbus no válida")
        return struct.unpack(">h", r[3:5])[0] * c["escala"]

    def lee(self):
        h = self._reg(self.c["registro_humedad"])
        time.sleep(0.05)
        return h, self._reg(self.c["registro_temperatura"])


def candidatos(v, base):
    """v: {función: [registro 0, 1, 2]} en bruto. Posibles lecturas, la más creíble primero."""
    L = []
    for f, r in v.items():
        for i, j in ((0, 1), (1, 0), (2, 1), (1, 2)):   # registro de humedad, registro de temperatura
            if r[i] is None or r[j] is None or not r[i]:
                continue
            for e in (0.1, 0.01):
                h, t = round(r[i] * e, 1), round(r[j] * e, 1)
                if 5 <= h <= 100 and -20 <= t <= 60:
                    puntos = ((f, i, j) in ((3, 0, 1), (4, 2, 1))) + 2 * (5 <= t <= 42) + 2 * (h >= 20) + (h > t)
                    L.append((-puntos, {**base, "funcion": f, "registro_humedad": i, "registro_temperatura": j, "escala": e, "h": h, "t": t}))
                    break
    r, vistos = [], set()
    for _, x in sorted(L, key=lambda x: x[0]):
        if (x["h"], x["t"]) not in vistos:
            vistos.add((x["h"], x["t"]))
            r.append(x)
    return r[:4]


def busca_modbus():
    """Prueba velocidades y direcciones hasta que un sensor RS485 conteste."""
    pp = puertos()
    if not pp:
        raise ValueError("No veo ningún adaptador USB-RS485 enchufado.")
    callado = True
    for p in pp:
        for bd, dirs in ((9600, (1, 2, 3)), (4800, (1, 2, 3)), (19200, (1,)), (2400, (1,)), (38400, (1,)), (115200, (1,))):
            base = {"puerto": p, "baudios": bd, "paridad": "N"}
            try:
                s = SensorModbus({**base, "direccion": 1, "funcion": 3, "escala": 1}, 0.3)
            except OSError:
                break
            try:
                for d in dirs:
                    s.c["direccion"] = d
                    v = {}
                    for f in (3, 4):
                        s.c["funcion"] = f
                        if s.vive():
                            callado = False
                            v[f] = [s.crudo(n) for n in range(3)]
                    r = candidatos(v, {**base, "direccion": d})
                    if r:
                        return r
            except OSError:
                break
            finally:
                s.cierra()
    if callado:
        raise ValueError("El adaptador está, pero el sensor no contesta. Revisa su alimentación y prueba a cruzar A y B.")
    raise ValueError("El sensor contesta, pero no entiendo sus datos. Hace falta su manual.")


class SensorSHT31:
    """SHT31 y SHT35: hablan igual. La dirección es 0x44 o 0x45 según la placa."""

    def __init__(self, c):
        import smbus
        self.b, self.d = smbus.SMBus(c["i2c_bus"]), c["i2c_direccion"]

    def cierra(self):
        self.b.close()

    def lee(self):
        try:
            return self._mide()
        except OSError:
            self.d ^= 1
            return self._mide()

    def _mide(self):
        self.b.write_i2c_block_data(self.d, 0x24, [0x00])
        time.sleep(0.03)
        r = self.b.read_i2c_block_data(self.d, 0x00, 6)
        for i in (0, 3):
            c = 0xFF
            for x in r[i:i + 2]:
                c ^= x
                for _ in range(8):
                    c = ((c << 1) ^ 0x31) & 0xFF if c & 0x80 else (c << 1) & 0xFF
            if c != r[i + 2]:
                raise OSError("CRC del SHT31")
        return 100 * (r[3] << 8 | r[4]) / 65535, -45 + 175 * (r[0] << 8 | r[1]) / 65535


class BusLibre:
    """I2C hecho por programa en pines corrientes: la pantalla de 3,5" ocupa los del I2C de fábrica.
    El sensor gasta tan poco que se alimenta de otro pin."""

    def __init__(self, vcc, sda, scl):
        from gpiozero import Device, OutputDevice
        self.v = OutputDevice(vcc, initial_value=True)
        try:
            f = Device.pin_factory
            self.c, self.d, self.alto = f.pin(scl), f.pin(sda), None
            self.c.output_with_state(1)
            self._sda(1)
        except Exception:
            self.v.close()
            raise
        time.sleep(0.05)

    def close(self):
        for p in (self.d, self.c):
            p.input_with_pull("floating")
        self.v.close()

    def _sda(self, v):   # nunca se fuerza a alto: se suelta y lo sube la resistencia
        if v != self.alto:
            self.alto = v
            if v:
                self.d.input_with_pull("up")
            else:
                self.d.output_with_state(0)

    def _pulso(self):
        self.c.state = 1
        r = int(bool(self.d.state))
        self.c.state = 0
        return r

    def _inicio(self, b):
        self._sda(1)
        self.c.state = 1
        self._sda(0)
        self.c.state = 0
        self._manda(b)

    def _fin(self):
        self._sda(0)
        self.c.state = 1
        self._sda(1)

    def _manda(self, b):
        for i in range(7, -1, -1):
            self._sda(b >> i & 1)
            self._pulso()
        self._sda(1)
        if self._pulso():
            raise OSError("el sensor no contesta")

    def write_i2c_block_data(self, d, orden, datos):
        try:
            self._inicio(d << 1)
            for b in (orden, *datos):
                self._manda(b)
        finally:
            self._fin()

    def read_i2c_block_data(self, d, _, n):
        try:
            self._inicio(d << 1 | 1)
            r = []
            for i in range(n):
                b = 0
                self._sda(1)
                for _ in range(8):
                    b = b << 1 | self._pulso()
                r.append(b)
                self._sda(int(i == n - 1))
                self._pulso()
            return r
        finally:
            self._fin()


class SensorLibre(SensorSHT31):
    """El mismo SHT31/SHT35 en los pines 36 (alimentación), 38 (SDA) y 40 (SCL)."""

    def __init__(self, c):
        self.b, self.d = BusLibre(c.get("vcc_gpio", 16), c.get("sda_gpio", 20), c.get("scl_gpio", 21)), c["i2c_direccion"]


class SensorLora:
    """Sensores LoRaWAN: escucha por MQTT (3.1.1, QoS 0) lo que publica el servidor ChirpStack de la antena central."""

    def __init__(self, c):
        self.c, self.b = c, b""
        self.s = socket.create_connection((c["servidor"], c["puerto_mqtt"]), 10)
        self.s.settimeout(20)
        t = lambda x: struct.pack(">H", len(x.encode())) + x.encode()
        u, p = c["usuario"], c["clave"]
        self._manda(0x10, t("MQTT") + bytes((4, 2 | (0x80 if u else 0) | (0x40 if u and p else 0))) + struct.pack(">H", 60)
                    + t("nebulizador-" + secrets.token_hex(4)) + (t(u) if u else b"") + (t(p) if u and p else b""))
        k, d = self._recibe()
        if k >> 4 != 2 or len(d) < 2 or d[1]:
            raise OSError("el servidor LoRa rechaza la conexión")
        self._manda(0x82, b"\x00\x01" + t(c["tema"]) + b"\x00")
        self.espera = False

    def _manda(self, k, d):
        n, l = len(d), b""
        while True:
            n, r = divmod(n, 128)
            l += bytes((r | (0x80 if n else 0),))
            if not n:
                break
        self.s.sendall(bytes((k,)) + l + d)

    def _recibe(self):
        """Un paquete completo. Si vence el tiempo, lo ya recibido se conserva para el siguiente intento."""
        while True:
            n = i = 0
            while len(self.b) > i + 1:
                x = self.b[i + 1]
                n |= (x & 127) << 7 * i
                i += 1
                if not x & 128:
                    if len(self.b) >= 1 + i + n:
                        k, d = self.b[0], self.b[1 + i:1 + i + n]
                        self.b = self.b[1 + i + n:]
                        return k, d
                    break
                if i == 4:
                    raise OSError("mensaje MQTT dañado")
            if n > 100000:
                raise OSError("mensaje MQTT demasiado grande")
            r = self.s.recv(4096)
            if not r:
                raise OSError("conexión LoRa cerrada")
            self.b += r

    def lee(self):
        """Devuelve la siguiente medida, o None si aún no ha llegado ninguna."""
        try:
            k, d = self._recibe()
        except socket.timeout:
            if self.espera:
                raise OSError("el servidor LoRa no responde")
            self._manda(0xC0, b"")
            self.espera = True
            return None
        self.espera = False
        if k >> 4 == 9 and d[-1] & 0x80:
            raise OSError("el servidor LoRa no permite leer ese tema")
        if k >> 4 != 3 or k & 1:   # solo publicaciones nuevas, nunca retenidas
            return None
        i = 2 + struct.unpack(">H", d[:2])[0] + (2 if k & 6 else 0)
        try:
            o = json.loads(d[i:]).get("object") or {}
            return float(o[self.c["campo_humedad"]]), float(o[self.c["campo_temperatura"]])
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("Mensaje LoRa sin humedad y temperatura: revisa el decodificador en ChirpStack")
            return None


class SensorSimulado:
    def __init__(self, rele):
        self.r, self.h, self.t, self.u = rele, 60.0, 30.0, time.monotonic()

    def lee(self):
        n = time.monotonic()
        d, self.u = n - self.u, n
        seco = 1 - self.h / 100
        self.h += d * ((50 - self.h) / 600 + (0.25 * seco if self.r.on else 0))
        self.t += d * ((32 - self.t) / 600 - (0.04 * seco if self.r.on else 0))
        return self.h, self.t


class Rele:
    def __init__(self, c):
        self.on, self.d = False, None
        if c["tipo"] == "gpio":
            from gpiozero import OutputDevice
            self.d = OutputDevice(c["gpio"], active_high=c.get("nivel", "alto") != "bajo", initial_value=False)

    def pon(self, v):
        if self.d and self.d.value != v:
            self.d.on() if v else self.d.off()
        self.on = v


class Termico:
    """Entrada del relé térmico. Un cambio cuenta cuando se repite 5 lecturas seguidas (medio segundo)."""

    def __init__(self, c):
        self.v, self.n, self.d, self.cerrado = False, 0, None, c.get("contacto") == "cerrado"
        if c["tipo"] == "gpio":
            from gpiozero import DigitalInputDevice
            self.d = DigitalInputDevice(c["gpio"], pull_up=True)

    def crudo(self):
        return bool(self.d) and bool(self.d.value) != self.cerrado

    def lee(self):
        self.n = self.n + 1 if self.crudo() != self.v else 0
        if self.n >= 5:
            self.v, self.n = not self.v, 0
        return self.v


def guarda(ruta, datos):
    tmp = ruta.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(datos, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, ruta)


def avisa_systemd(m):
    d = os.environ.get("NOTIFY_SOCKET")
    if d:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(m.encode(), "\0" + d[1:] if d[0] == "@" else d)


class Ayudante:
    """Habla con ayudante.py, que es quien tiene permisos de administrador."""

    def pide(self, orden, **k):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(120)
            try:
                s.connect("/run/nebulizador-ayudante.sock")
                s.sendall(json.dumps({"orden": orden, **k}).encode() + b"\n")
                b = b""
                while True:
                    x = s.recv(65536)
                    if not x:
                        break
                    b += x
                r = json.loads(b)
            except (OSError, ValueError):
                raise ValueError("Esta función no está disponible ahora mismo")
        if "error" in r:
            raise ValueError(r["error"])
        return r["ok"]


class AyudanteSimulado:
    def __init__(self):
        self.r = {"modo": "wifi", "nombre": "Casa", "ip": "192.168.1.45", "clave": "", "poca_corriente": False}

    def pide(self, orden, **k):
        if orden == "red":
            return dict(self.r)
        if orden == "lista":
            return [{"nombre": "Casa", "senal": 88, "abierta": False}, {"nombre": "Invernadero", "senal": 61, "abierta": False}, {"nombre": "Invitados", "senal": 40, "abierta": True}]
        if orden == "conecta":
            if k["clave"] and len(k["clave"]) < 8:
                raise ValueError("La contraseña del wifi tiene al menos 8 caracteres")
            self.r.update(modo="wifi", nombre=k["nombre"], ip="192.168.1.45", clave="")
        elif orden == "propia":
            self.r.update(modo="propia", nombre="DripFresh-A1B2", ip="10.42.0.1", clave="ejemplo234")
        elif orden == "busca":
            return None
        else:
            raise ValueError("En la simulación no se puede")


class Equipo:
    def __init__(self, cfg, datos, simulado):
        self.cfg, self.ruta, self.sim = cfg, datos / "ajustes.json", simulado
        self.cont = datos / "contadores.json"
        self.sens = datos / "sensor.json"
        try:   # lo reconocido la última vez manda sobre la instalación
            s = json.loads(self.sens.read_text(encoding="utf-8"))
            if s["tipo"] in ("sht31", "libre", "modbus"):
                cfg["sensor"] = {**cfg["sensor"], **s}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.lock, self.vivo = threading.RLock(), True
        self.datos, self.ayudante, self.red = datos, AyudanteSimulado() if simulado else Ayudante(), {}
        a = copy.deepcopy(AJUSTES)
        if self.ruta.exists():
            try:
                a = validar(json.loads(self.ruta.read_text(encoding="utf-8")), a)
            except (ValueError, OSError):
                log.exception("Ajustes dañados: arranco parado con los de fábrica")
        fijo = a["marcha"] == "fijo"
        if fijo:   # tras un corte de luz, la marcha continua no vuelve sola
            a["marcha"] = "parado"
        self.m = Motor(a)
        if fijo:
            self.m.nota = "El equipo se ha reiniciado y estaba en Siempre encendido. Actívalo de nuevo si quieres."
        try:
            c = json.loads(self.cont.read_text())
            self.m.arranques, self.m.segundos = int(c["arranques"]), float(c["segundos"])
            self.m.salto = c.get("salto") or None
        except (OSError, ValueError, KeyError, TypeError):
            pass
        sim = {"tipo": "simulado"}
        self.rele = Rele(sim if simulado else cfg["rele"])
        self.valvula = Rele(sim if simulado else cfg["valvula"])
        self.termico = Termico(sim if simulado else cfg["termico"])
        self.lect, self.cuando, self.aviso = None, -1e9, "Iniciando"
        self.hist = deque(maxlen=720)   # un punto cada 2 minutos: 24 horas
        self.vista = None
        self.animado = False

    def lee_sensor(self):
        s, avisado, fallos = None, False, 0
        while self.vivo:
            try:
                if s is None:
                    if fallos >= 3 and not self.sim and self.cfg["sensor"]["tipo"] != "lora":   # han cambiado de sensor, o es nuevo
                        fallos = 0
                        self.detecta()
                    c = self.cfg["sensor"]
                    s = SensorSimulado(self.rele) if self.sim else {"modbus": SensorModbus, "sht31": SensorSHT31, "libre": SensorLibre, "lora": SensorLora}[c["tipo"]](c)
                r = s.lee()
                if r is None:
                    continue
                h, t = r
                if not (0 <= h <= 100 and -40 <= t <= 80):
                    raise ValueError(f"lectura imposible: {h} {t}")
                with self.lock:
                    self.lect, self.cuando = (h, t), time.monotonic()
                avisado, fallos = False, 0
            except Exception as e:  # el sensor nunca debe tumbar el control
                fallos += 1
                if not avisado:
                    log.warning("Sensor: %s", e)
                    avisado = True
                self._suelta(s)
                s = None
            time.sleep(2)

    @staticmethod
    def _suelta(s):
        try:
            s.cierra()
        except (AttributeError, OSError):
            pass

    def detecta(self):
        """Reconoce el sensor sin preguntar: primero en los pines, después en los adaptadores RS485."""
        c = self.cfg["sensor"]
        n = None
        sda, scl = c.get("sda_gpio", 20), c.get("scl_gpio", 21)
        for clase, x in ((SensorSHT31, {"tipo": "sht31"}), (SensorLibre, {"tipo": "libre", "sda_gpio": sda, "scl_gpio": scl}),
                         (SensorLibre, {"tipo": "libre", "sda_gpio": scl, "scl_gpio": sda})):   # por si SDA y SCL están cruzados
            s = None
            try:
                s = clase({**c, **x})
                s.lee()
                n = x
                break
            except Exception as e:
                log.debug("%s: %s", x, e)
            finally:
                self._suelta(s)
        if not n:
            if not puertos():
                raise OSError("no hay ningún sensor en los pines ni en el USB")
            try:
                L = busca_modbus()
            except ValueError as e:
                raise OSError(e)
            iguales = ("funcion", "registro_humedad", "registro_temperatura", "escala")
            x = next((x for x in L if c["tipo"] == "modbus" and self.sens.exists() and all(x[k] == c[k] for k in iguales)), L[0])
            n = {"tipo": "modbus", **{k: v for k, v in x.items() if k not in ("h", "t")}}
        self.cfg["sensor"] = {**c, **n}
        try:
            guarda(self.sens, n)
        except OSError:
            log.exception("No se pudo guardar el sensor")
        log.info("Sensor reconocido: %s", n)

    def mira_red(self):
        try:
            self.red = self.ayudante.pide("red")
        except ValueError:
            self.red = {}

    def vigila_red(self):
        while self.vivo:
            self.mira_red()
            time.sleep(15)

    def lectura(self):
        return self.lect if time.monotonic() - self.cuando < self.cfg["sensor"]["caduca"] else None

    def bucle(self):
        minuto = guardado = time.monotonic()
        salto = self.m.salto
        try:
            while self.vivo:
                t, l = time.monotonic(), time.localtime()
                with self.lock:
                    b, self.aviso = self.m.paso(t, time.strftime("%d/%m %H:%M", l), l.tm_wday, l.tm_hour * 60 + l.tm_min, l.tm_year >= 2026, self.lectura(), self.termico.lee())
                    if b:                       # nunca los dos a la vez: primero se suelta uno
                        self.valvula.pon(False)
                    self.rele.pon(b)
                    self.valvula.pon(self.m.valvula(t))
                    if self.m.salto != salto:
                        salto = self.m.salto
                        log.warning("Térmico de la bomba: %s", f"ha saltado, {salto}" if salto else "revisado")
                        self.guarda_cont()
                    if t - minuto >= 120:
                        minuto = t
                        x = self.lectura()
                        self.hist.append([round(x[0], 1), round(x[1], 1), int(b)] if x else [None, None, int(b)])
                    if t - guardado >= 3600:
                        guardado = t
                        self.guarda_cont()
                avisa_systemd("WATCHDOG=1")
                time.sleep(0.1)
        finally:
            queda = DESCARGA if self.rele.on else self.m.fin_descarga - time.monotonic()
            self.rele.pon(False)
            if queda > 0:   # también se descarga al apagar o actualizar
                self.valvula.pon(True)
                time.sleep(min(queda, DESCARGA))
            self.valvula.pon(False)

    def guarda_cont(self):
        try:
            guarda(self.cont, {"arranques": self.m.arranques, "segundos": self.m.segundos, "salto": self.m.salto})
        except OSError:
            log.exception("No se pudieron guardar los contadores")

    def estado(self, local):
        with self.lock:
            x = self.lectura()
            return {"version": VERSION, "marca": self.cfg["marca"], "color": self.cfg["color"], "simulado": self.sim, "hora": time.strftime("%Y-%m-%dT%H:%M"),
                    "h": x and round(x[0], 1), "t": x and round(x[1], 1), "bomba": self.m.bomba, "valvula": self.valvula.on, "termico": {"hora": self.m.salto, "saltado": self.m.termico} if self.m.salto else None, "manual": bool(self.m.fin_manual),
                    "aviso": self.aviso, "cuenta": self.m.cuenta(time.monotonic()), "ajustes": self.m.a, "registro": list(self.m.registro)[:30], "hist": list(self.hist),
                    "arranques": self.m.arranques, "horas": round(self.m.segundos / 3600, 1),
                    "sensor": "simulado" if self.sim else {"lora": "LoRa", "modbus": "RS485"}.get(self.cfg["sensor"]["tipo"], "a los pines"),
                    "pin": self.cfg["pin"] if local else None, "red": self.red if local else {**self.red, "clave": ""}, "puerto": self.cfg["puerto"],
                    "pantalla": round(time.monotonic() - self.vista, 1) if local and self.vista else None}

    def ajusta(self, d):
        with self.lock:
            a = validar(d, self.m.a)
            guarda(self.ruta, a)
            if (a["modo"], a["marcha"]) != (self.m.a["modo"], self.m.a["marcha"]):
                self.m._para(time.monotonic())
                self.m.nota = ""
            self.m.a = a

    def revisado(self):
        with self.lock:
            self.m.revisado()

    def manual(self, v):
        with self.lock:
            if self.m.salto:
                raise ValueError("Ha saltado el térmico de la bomba")
            if self.m.a["marcha"] == "fijo":
                raise ValueError("Está en Siempre encendido")
            self.m.manual(time.monotonic(), time.strftime("%d/%m %H:%M"), v)

    def pon_hora(self, txt):
        s = time.mktime(time.strptime(txt, "%Y-%m-%dT%H:%M"))
        if not 1767225600 <= s < 4102444800:
            raise ValueError("fecha")
        if self.sim:
            raise ValueError("en modo simulado no se cambia la hora")
        time.clock_settime(time.CLOCK_REALTIME, s)
        import fcntl   # solo existe en Linux
        try:
            g = time.gmtime(s)
            with open("/dev/rtc0", "rb") as f:   # RTC_SET_TIME
                fcntl.ioctl(f, 0x4024700A, struct.pack("9i", g.tm_sec, g.tm_min, g.tm_hour, g.tm_mday, g.tm_mon - 1, g.tm_year - 1900, 0, 0, 0))
        except OSError as e:
            log.warning("Hora puesta, pero sin guardar en el reloj con pila: %s", e)


def servidor(eq):
    sesiones, fallos, cerrojo = {}, {}, threading.Lock()

    class H(BaseHTTPRequestHandler):
        timeout = 10
        server_version, sys_version = "Nebulizador", ""

        def log_message(self, *a):
            pass

        def envia(self, cod, cuerpo, tipo="application/json", extra=()):
            b = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
            self.send_response(cod)
            for k, v in (("Content-Type", tipo), ("Content-Length", str(len(b))), ("Cache-Control", "no-store"),
                         ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"), *extra):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def local(self):
            return self.client_address[0] == "127.0.0.1" and self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

        def dentro(self):
            c = dict(p.strip().split("=", 1) for p in self.headers.get("Cookie", "").split(";") if "=" in p).get("neb", "")
            with cerrojo:
                return self.local() or sesiones.get(c, 0) > time.monotonic()

        def con_animacion(self):
            return self.local() and not eq.animado and recien_encendido()

        def do_GET(self):
            if self.path == "/":
                html = (AQUI / "index.html").read_bytes().partition(PELI)[0] + b"</body></html>"
                if self.con_animacion():
                    html = html.replace(b"<!--ARRANQUE-->", ANIMACION, 1)
                self.envia(200, html, "text/html; charset=utf-8")
            elif self.path == "/arranque.webm" and self.con_animacion():
                eq.animado = True   # una vez por encendido
                self.envia(200, base64.b64decode((AQUI / "index.html").read_bytes().partition(PELI)[2].partition(b"-->")[0]), "video/webm")
            elif self.path == "/logo":
                f = Path(eq.cfg["logo"])
                self.envia(200, f.read_bytes(), "image/png") if f.is_file() else self.envia(404, {"error": "sin logo"})
            elif self.path == "/api/estado":
                if self.local() and self.headers.get("User-Agent", "").startswith("Mozilla"):
                    eq.vista = time.monotonic()   # la app de la pantalla está viva
                self.envia(200, eq.estado(self.local())) if self.dentro() else self.envia(401, {"error": "pin"})
            else:
                self.envia(404, {"error": "no existe"})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                # La cabecera propia impide que otra web mande órdenes desde el navegador
                sube = self.path == "/api/actualizar"
                if not 0 < n < (3_000_000 if sube else 20000) or self.headers.get("X-Nebulizador") != "1":
                    return self.envia(400, {"error": "petición no válida"})
                if sube:
                    if not self.dentro():
                        return self.envia(401, {"error": "pin"})
                    f = eq.datos / "nueva.zip"
                    f.write_bytes(self.rfile.read(n))
                    try:
                        return self.envia(200, {"version": eq.ayudante.pide("actualiza")})
                    finally:
                        f.unlink(missing_ok=True)
                d = json.loads(self.rfile.read(n))
                if not isinstance(d, dict):
                    raise ValueError("formato")
                if self.path == "/api/pin":
                    return self.pin(str(d.get("pin", "")))
                if not self.dentro():
                    return self.envia(401, {"error": "pin"})
                if self.path == "/api/ajustes":
                    eq.ajusta(d)
                elif self.path == "/api/manual":
                    eq.manual(d.get("arrancar") is True)
                elif self.path == "/api/termico":
                    eq.revisado()
                elif self.path == "/api/hora":
                    eq.pon_hora(str(d.get("hora", "")))
                elif self.path == "/api/wifi/lista":
                    return self.envia(200, {"redes": eq.ayudante.pide("lista")})
                elif self.path == "/api/wifi/conecta":
                    eq.ayudante.pide("conecta", nombre=str(d.get("nombre", "")), clave=str(d.get("clave", "")))
                    eq.mira_red()
                elif self.path == "/api/wifi/propia":
                    eq.ayudante.pide("propia")
                    eq.mira_red()
                elif self.path == "/api/busca":
                    return self.envia(200, {"version": eq.ayudante.pide("busca")})
                elif self.path == "/api/pantalla":
                    eq.ayudante.pide("pantalla", tipo=str(d.get("tipo", "")))
                elif self.path in ("/api/toque", "/api/calibra"):
                    if not self.local():
                        raise ValueError("Solo desde la pantalla del equipo")
                    if self.path == "/api/toque":
                        return self.envia(200, {"toque": eq.ayudante.pide("toque")})
                    eq.ayudante.pide("calibra", puntos=d.get("puntos"))
                    eq.mira_red()
                elif self.path == "/api/tecnico":
                    if not self.local():
                        raise ValueError("Solo desde la pantalla del equipo")
                    eq.ayudante.pide("tecnico")
                elif self.path == "/api/energia":
                    eq.ayudante.pide("energia", accion=str(d.get("accion", "")))
                else:
                    return self.envia(404, {"error": "no existe"})
                self.envia(200, eq.estado(self.local()))
            except (ValueError, KeyError, TypeError) as e:
                self.envia(400, {"error": str(e)})
            except OSError as e:
                log.error("Petición fallida: %s", e)
                self.envia(500, {"error": "no se pudo guardar"})

        def pin(self, p):
            ip, t = self.client_address[0], time.monotonic()
            with cerrojo:
                n, hasta = fallos.get(ip, (0, 0))
                if t < hasta:
                    return self.envia(429, {"error": "Demasiados intentos. Espera un minuto."})
                if not eq.cfg["pin"] or not hmac.compare_digest(p.encode(), eq.cfg["pin"].encode()):
                    fallos[ip] = (0, t + 60) if n >= 4 else (n + 1, 0)
                    return self.envia(401, {"error": "PIN incorrecto"})
                fallos.pop(ip, None)
                for k in [k for k, v in sesiones.items() if v < t]:
                    del sesiones[k]
                s = secrets.token_urlsafe(32)
                sesiones[s] = t + 30 * 86400
            self.envia(200, {"ok": True}, extra=(("Set-Cookie", f"neb={s}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"),))

    return ThreadingHTTPServer(("0.0.0.0", eq.cfg["puerto"]), H)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--simular", action="store_true", help="sin sensor ni relé reales")
    p.add_argument("--config", type=Path, default=Path("/etc/nebulizador/config.json"))
    p.add_argument("--datos", type=Path, default=Path("/var/lib/nebulizador"))
    o = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = copy.deepcopy(CONFIG)
    if o.config.exists():
        for k, v in json.loads(o.config.read_text(encoding="utf-8")).items():
            cfg[k].update(v) if isinstance(v, dict) else cfg.__setitem__(k, v)
    elif not o.simular:
        raise SystemExit(f"Falta {o.config}")
    if cfg["color"] == "#0b4f9e":   # azul provisional de las primeras versiones
        cfg["color"] = "#055296"
    o.datos.mkdir(parents=True, exist_ok=True)
    eq = Equipo(cfg, o.datos, o.simular)
    srv = servidor(eq)
    signal.signal(signal.SIGTERM, lambda *_: setattr(eq, "vivo", False))
    threading.Thread(target=eq.lee_sensor, daemon=True).start()
    threading.Thread(target=eq.vigila_red, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    avisa_systemd("READY=1")
    log.info("Listo en http://127.0.0.1:%s", cfg["puerto"])
    try:
        eq.bucle()
    except KeyboardInterrupt:
        pass
    finally:
        eq.rele.pon(False)
        eq.valvula.pon(False)
        eq.guarda_cont()


if __name__ == "__main__":
    main()
