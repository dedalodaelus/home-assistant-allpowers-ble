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

| Modelo/perfil | Estado |
|---|---|
| R600 canónico, revisión `0.3` (`0x03`) | Perfil reconocido por código; HIL Gold para firmware `0.2` en las rutas observadas `local_adapter` y `active_proxy`, con assurance `operator_attested`. Gold excluye `car_charger`, que se mantuvo desactivado de forma segura durante la cualificación y sigue sin verificar; consulta el [alcance](docs/compatibility.md#write-authorization-and-hardware-support-tiers). |
| VOLIX P1800 canónico, revisión `0.3` (`0x03`) | Perfil reconocido por código; cualificación HIL física sin calificar (la matriz no contiene firmware y ruta observada exactos) |
| Identidades amplias o desconocidas, incluidos candidatos `AP S*` | Experimental, solo lectura tras prueba activa del protocolo |
| AP S500 / AP S700 V2 | Rechazados: revisión de protocolo diferente |

El reconocimiento del perfil de código no equivale a cualificación física. Los
candidatos desconocidos siguen en solo lectura y los modelos rechazados continúan
rechazados. Consulta la [matriz completa](docs/compatibility.md).


Los niveles internos de soporte de hardware resumen evidencia física revisada
por modelo, revisión de hardware, firmware y ruta BLE observada. No son
calificaciones de Home Assistant Integration Quality Scale ni autorizan
escrituras. Consulta [compatibilidad y niveles de soporte](docs/compatibility.md#write-authorization-and-hardware-support-tiers).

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
