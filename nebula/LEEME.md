# Controlador Drip&Fresh · versión de prueba 0.6.3

Prototipo. Probado con sensor y relé simulados; falta probarlo en una Raspberry real. **No conectes la bomba todavía.**

## Pasar la carpeta a la tarjeta desde Windows

Con la microSD en el PC, copia la carpeta `nebula` a la unidad `system-boot` (en Raspberry Pi OS se llama `bootfs`). Si Windows ofrece formatear otra unidad, di que no. En la Raspberry aparecerá en `/boot/firmware/nebula`.

## Instalar en la Raspberry con Ubuntu

Con la Raspberry conectada a internet, en la **terminal de Ubuntu de la Raspberry**, entra con `cd /boot/firmware/nebula` y usa **una** de estas líneas:

    sudo bash instalar.sh prueba     # sensor SHT31 conectado a los pines
    sudo bash instalar.sh cable      # sensor RS485 por cable
    sudo bash instalar.sh lora       # sensores LoRaWAN con antena central

Y después:

    sudo reboot

La app se abre sola en la pantalla. También sirve para Raspberry Pi OS, con o sin escritorio. Desde el móvil, en la misma wifi: `http://IP-DE-LA-RASPBERRY:8080`. El PIN sale en "Equipo".

Para pasar de un tipo de sensor a otro, repite la instalación con la otra palabra. Se conservan el PIN y los ajustes.

## Pantalla cerrada

El equipo arranca directamente en la app, sin escritorio debajo, y la vuelve a abrir si se cierra. Un equipo con una versión anterior se convierte solo al actualizarse: instala lo que falta y se reinicia una vez, con la bomba parada. Si la app no aparece en 7 minutos y hay escritorio, vuelve a él.

Salida para el técnico, solo en la pantalla del equipo y si tiene escritorio: en Equipo, mantén pulsada la ficha **Versión** 5 segundos. Sale al escritorio hasta el siguiente reinicio.

## Arranque

Mientras carga el sistema sale el logo fijo (`nebulizador-logo`) y, al abrirse la app, una animación. La animación solo se ve en la pantalla del equipo y al encenderlo; un toque la salta. Para quitar las letras del arranque se añaden opciones a `cmdline.txt`; la copia original queda al lado, en `cmdline-antes-de-dripfresh.txt`.

## Pantalla de 3,5" en los pines (480x320, SPI, táctil XPT2046)

En Equipo > Pantalla, elige la de 3,5". El equipo prepara el arranque y se apaga. Con la corriente quitada, monta la pantalla en los pines 1 a 26 (los del lado contrario a los USB) y enciende: pide cinco toques para ajustar el táctil. Ocupa los pines del sensor SHT31 y los de 5 V del relé. Para volver al HDMI, haz lo mismo desde el móvil.

## Actualizaciones

El equipo mira cada 15 días si hay versión nueva en la dirección `actualizaciones` de `config.json`, y la instala sola cuando la bomba está parada. Si la nueva no arranca, vuelve a la anterior. No se actualiza en "Siempre encendido".

También se puede en Equipo > Actualizar o, desde el móvil, subiendo el zip a mano. Para desactivarlo: `"actualizar_solo": false`.

Quien controle esa cuenta de GitHub, o tenga el PIN, puede cambiar el programa del equipo. Usa verificación en dos pasos. Antes de vender, hay que firmar las actualizaciones.

## Si algo falla

    sudo systemctl status nebulizador nebulizador-panel
    sudo journalctl -u nebulizador -u nebulizador-panel -n 60

## Conexiones para la prueba

Apaga y desenchufa la Raspberry antes de tocar cables.

| De | A la Raspberry |
|---|---|
| SHT31 rojo (VCC) | pin 1 (3,3 V) |
| SHT31 blanco (SDA) | pin 3 |
| SHT31 amarillo (SCL) | pin 5 |
| SHT31 negro (GND) | pin 9 |
| Módulo de relés DC+ | 5 V: pin 2, o el borne +5V de un adaptador USB si la pantalla tapa los pines |
| Módulo de relés DC- | GND: pin 6, o el borne GND del mismo adaptador |
| Relé de la bomba, IN1 | pin 29 (GPIO 5) |
| Relé de la válvula de descarga, IN2 | pin 31 (GPIO 6) |
| Contacto auxiliar del térmico (97-98) | pin 33 (GPIO 13) y pin 34 (masa) |

El contacto del térmico tiene que llegar **sin tensión**. Si en el cuadro ese contacto lleva 24 V o 230 V (por ejemplo, para un piloto), pon en medio un relé auxiliar con la bobina de esa tensión y lleva a la Raspberry el contacto del auxiliar.

Deja vacía la salida del relé: basta con ver encenderse su luz.

Los relés se activan con nivel alto: en el módulo rojo, los puentes S1 y S2 van en **High**. Para un módulo que solo se active con nivel bajo, añade `"nivel": "bajo"` en `rele` y `valvula`.

## Sensor por cable (RS485)

Se conecta con un adaptador USB. Los registros de `/etc/nebulizador/config.json` son un ejemplo: hay que poner los del manual del sensor elegido.

## Sensores LoRa

Hacen falta sensores LoRaWAN de 868 MHz y una antena central (gateway) con servidor ChirpStack accesible por MQTT en la red local. En ChirpStack, el decodificador del sensor debe dar `Hum_SHT` y `TempC_SHT`; si usa otros nombres, cámbialos en `campo_humedad` y `campo_temperatura`.

- Pon la dirección de la antena en `servidor`.
- Con varios sensores en la misma red, cambia el segundo `+` de `tema` por el DevEUI del sensor que manda. Si no, se mezclan sus medidas.
- Un sensor a pilas no mide sin parar. Ponlo a enviar cada 1 o 2 minutos. `caduca` son los segundos sin datos tras los que la bomba para: 600 de fábrica.

## Cambiar la configuración

    sudo nano /etc/nebulizador/config.json
    sudo systemctl restart nebulizador

Logo: pon `logo.png` en esta carpeta antes de instalar. Reloj DS3231: añade `dtoverlay=i2c-rtc,ds3231` a `/boot/firmware/config.txt`.

## Sensor

El equipo reconoce solo el sensor, también si se cambia por otro: prueba primero los pines del I2C (SHT31 y SHT35, direcciones 0x44 y 0x45), luego los pines 36 (VCC), 38 (SDA), 40 (SCL) y 39 (masa), que quedan libres con la pantalla de 3,5" puesta, y después los adaptadores USB-RS485. En RS485 recorre velocidades de 2400 a 115200 y las direcciones 1 a 3, y lee los registros 0 a 2 con las funciones 3 y 4. Lo reconocido se guarda en `/var/lib/nebulizador/sensor.json` y manda sobre `config.json`.

En RS485, si las dos medidas podrían ser humedad o temperatura, supone el orden más habitual. Con un modelo nuevo, comprueba que sale bien. No sirve para sensores que mandan los datos en coma flotante o en otros registros. Los sensores LoRa se configuran en `config.json`.

## Protecciones incluidas

- Cada vez que la bomba para, por lo que sea, la válvula de descarga se abre 5 segundos. Nunca está abierta con la bomba en marcha: si el tiempo apagado es menor de 5 segundos, se cierra al arrancar.
- Si salta el térmico, la bomba para en todos los modos y sale un aviso a pantalla completa. No vuelve a arrancar hasta rearmarlo en el cuadro y tocar "Volver a funcionar". Si se usa el contacto 95-96, pon `"contacto": "cerrado"` en `termico`.
- Ningún arranque temporizado o a mano pasa de 10 minutos. "Siempre encendido" no tiene límite y no mira horario ni sensor.
- Tras un corte de luz, "Siempre encendido" vuelve en Parado; "Temporizado" sigue solo.
- Si el sensor deja de dar datos, los modos con sensor paran la bomba.
- Si la hora no es fiable, el temporizado no arranca. Si el programa se bloquea, el sistema lo reinicia.

El relé solo da la orden. Las protecciones de la bomba van en su cuadro, que debe poder pararla por sí mismo: un relé puede quedarse pegado.

## Para fabricar varios equipos

No clones una tarjeta ya instalada: todos tendrían el mismo PIN. La conexión desde el móvil no va cifrada: úsala solo en una wifi privada y no la abras a internet.

## Probarlo en un PC, sin Raspberry

En Windows: instala Python desde python.org y abre `PROBAR-EN-WINDOWS.bat`. En Ubuntu:

    python3 controlador.py --simular --datos ./datos

Y abre http://127.0.0.1:8080. El sensor y el relé son simulados.
