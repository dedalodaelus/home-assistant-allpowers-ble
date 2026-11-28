# ALLPOWERS BLE para Home Assistant

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.10.4%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://www.hacs.xyz/)
[![CI](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml)
[![Licencia: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README.md)

<p align="center"><img src="https://raw.githubusercontent.com/dedalodaelus/home-assistant-allpowers-ble/main/docs/assets/branding/readme-banner.png" alt="Integración comunitaria ALLPOWERS BLE para Home Assistant" width="560"></p>

Conecta estaciones ALLPOWERS compatibles con Home Assistant mediante Bluetooth
local, usando un adaptador local o un ESPHome Bluetooth Proxy con conexiones
**activas**. Home Assistant selecciona y actualiza la ruta BLE al reconectar.
No requiere nube del fabricante ni un componente ESPHome en la estación.

## Funciones

- Descubrimiento automático y configuración desde la interfaz; admite varias
  estaciones.
- Entidades de batería, potencia, tiempo restante, salidas, ajustes, versiones,
  señal y estado.
- Polling local de estado con notificaciones push, reconexión y recuperación de ruta.
- Controles condicionados por datos recientes que conservan estados de salida
  documentados y bits de ajustes no relacionados.
- Diagnósticos redactados y Repairs para problemas persistentes que requieren acción.

## Compatibilidad

| Modelo | Versión HW | Firmware | Ruta | Cualificación | Comandos de escritura |
|---|---|---|---|---|:---:|
| R600 | 0.3 | 0.2 | Adaptador local | 🥇 Gold (1) | ✅ |
| R600 | 0.3 | 0.2 | Proxy activo | 🥇 Gold (1) | ✅ |
| VOLIX P1800 | 0.3 | 0xF1 (2) | — | Sin cualificar | ✅ |
| AP S500 | — | — | — | No compatible | ❌ |
| AP S700 V2 | — | — | — | No compatible | ❌ |
| Otros modelos / revisiones | — | — | — | Experimental (3) | ❌ |

✅ Comandos de escritura disponibles · ❌ Comandos de escritura no disponibles

**Notas**

1. Cualificación Gold atestiguada por el operador, excluido el control experimental del cargador de coche (desactivado por defecto).
2. Firmware reportado en la [PR #183](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/183), sin cualificación HIL para una ruta concreta.
3. El soporte experimental de solo lectura requiere superar una prueba activa GATT y de protocolo.

La cualificación se limita al modelo, versión de hardware, firmware y ruta BLE observada exactos. La disponibilidad de escritura depende del perfil reconocido y de las comprobaciones de seguridad en tiempo de ejecución, no del nivel de cualificación. Los firmwares y rutas no indicados siguen sin cualificar. Un guion indica información no registrada o no aplicable. Estos niveles de soporte de hardware son propios del proyecto, no calificaciones de Home Assistant Integration Quality Scale.

Consulta la [matriz completa de compatibilidad y los niveles de soporte de hardware](docs/compatibility.md#write-authorization-and-hardware-support-tiers).

Los colaboradores pueden iniciar una sesión HIL guiada con
`python -m scripts.hil onboard`. El asistente se detiene antes de exportar si
faltan resultados, ruta, build o evidencias requeridas. Una ejecución correcta
sigue sin cualificar hasta que las observaciones físicas se validen con una
procedencia explícita `operator_attested` o `independently_reviewed`. El flujo
ofrece ambas rutas y no exige una segunda persona para la autoatestación. El ZIP
conserva una instantánea de evidencias previa a la revisión y ninguna ruta
cambia la autorización de escritura en tiempo de ejecución. Consulta la
[guía de la CLI HIL](docs/hil-cli.md#contributor-quickstart).

## Requisitos e instalación

- Mínimo de soporte del proyecto: Home Assistant **2026.10.4**. Coincide con
  la versión fijada para las pruebas con Core real; las versiones anteriores
  quedan fuera de la política de soporte declarada, pero no se afirman como
  técnicamente incompatibles.
- Un adaptador Bluetooth local conectable o un ESPHome Bluetooth Proxy **activo**.
  Un proxy pasivo no mantiene la conexión GATT necesaria.
- Estación encendida y dentro de un alcance BLE fiable.

Instalación recomendada con HACS:

1. Abre **HACS → Integraciones → ⋮ → Repositorios personalizados**.
2. Añade `https://github.com/dedalodaelus/home-assistant-allpowers-ble` con la
   categoría **Integración**.
3. Instala **ALLPOWERS BLE** y reinicia Home Assistant.
4. Abre **Ajustes → Dispositivos y servicios** y acepta el descubrimiento, o
   selecciona **Añadir integración → ALLPOWERS BLE**.

Para la instalación manual, copia únicamente este directorio en la configuración
de Home Assistant y reinicia:

```text
custom_components/allpowers_ble/
```

Home Assistant elige una ruta Bluetooth disponible. Tras una desconexión, la
integración vuelve a resolver la ruta y puede reconectar mediante otro adaptador
o proxy activo disponible.

## Seguridad y limitaciones

> **Aviso:** No uses esta integración como enclavamiento de seguridad para cargas
> críticas desatendidas. Una llamada de servicio completada significa que el
> comando se envió por BLE, no que el dispositivo lo haya confirmado físicamente.
> Las entidades solo cambian mediante telemetría, que puede quedar obsoleta o no
> estar disponible.

Las escrituras requieren instantáneas recientes de la misma sesión y capacidades
verificadas. Los perfiles experimentales son de solo lectura. Una notificación
coincidente muestra convergencia observada, pero no demuestra causalidad: el
protocolo no tiene ID de transacción. La cualificación HIL acotada del R600 no
califica otro firmware, ruta o perfil ni concede autorización de escritura.
Revisa el
[modelo de seguridad completo](docs/user-guide.es.md#seguridad-de-las-escrituras)
antes de activar controles o automatizaciones.

## Documentación y soporte

- [Guía de usuario completa](docs/user-guide.es.md)
  · [User guide in English](docs/user-guide.md)
- [Compatibilidad](docs/compatibility.md)
  · [Resolución de problemas](docs/troubleshooting.md)
- [Arquitectura](docs/architecture/README.md)
  ·
  [Protocolo](docs/protocol.md)
  ·
  [Desarrollo](docs/development.md)
- [Reportar un fallo o compatibilidad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose)
  · [Reportar una vulnerabilidad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new)
- Integración personalizada comunitaria, no forma parte de Home Assistant Core ni
  recibe su soporte. [Licencia MIT](LICENSE).
