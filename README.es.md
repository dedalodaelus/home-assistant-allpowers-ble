# ALLPOWERS BLE para Home Assistant

<!-- BEGIN HA BASELINE BADGE (managed by scripts/sync_ha_test_deps.py) -->
[![Versión probada de Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.12.3-41BDF5.svg)](https://www.home-assistant.io/)
<!-- END HA BASELINE BADGE -->

[![Marketplace](https://img.shields.io/badge/Marketplace-Listed-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![CI](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml)
[![Licencia: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README.md)

<p align="center"><img src="https://raw.githubusercontent.com/dedalodaelus/home-assistant-allpowers-ble/main/docs/assets/branding/readme-banner.png" alt="Integración comunitaria ALLPOWERS BLE para Home Assistant" width="560"></p>

Monitoriza y controla estaciones de energía portátiles ALLPOWERS compatibles
directamente desde Home Assistant mediante Bluetooth local. No requiere la nube
ni una cuenta del fabricante para el uso habitual. Utiliza un adaptador Bluetooth
local o un ESPHome Bluetooth Proxy **activo**.

## Funciones

- **Monitorización:** nivel de batería, potencia de entrada y salida, tiempo
  restante, estado de las salidas e información del dispositivo.
- **Controles:** enciende y apaga las salidas de CA, CC y luz, y configura el
  modo ECO, el apagado automático y los modos de carga donde sean compatibles.
- **Descubrimiento automático:** configura las estaciones desde Home Assistant.
- **Varios dispositivos:** monitoriza y controla varias estaciones de forma
  independiente.
- **Reconexión automática:** recupera las conexiones Bluetooth mediante
  adaptadores o proxies disponibles con capacidad de conexión.
- **Diagnósticos:** consulta el estado de la conexión y recibe avisos de
  reparación de Home Assistant que requieren acción.
- **Idiomas:** inglés y español, además de traducciones comunitarias asistidas
  por máquina (alemán, francés, ucraniano, polaco, italiano, neerlandés,
  portugués (Brasil y Portugal), chino simplificado y japonés).

Las funciones disponibles dependen del modelo y la revisión de hardware.

Las traducciones distintas del inglés y el español son traducciones
comunitarias asistidas por máquina y pueden contener errores; los textos que
falten se muestran en inglés. Las correcciones de hablantes nativos son
bienvenidas: edita solo el archivo
`custom_components/allpowers_ble/translations/<idioma>.json` correspondiente y
abre una pull request (consulta [Contribuir](CONTRIBUTING.md#translations)).

## Compatibilidad

| Modelo | Monitorización | Controles | Validación de hardware |
|---|:---:|:---:|---|
| R600 (HW 0.3) | ✅ | ✅ | 🥇 Gold¹ |
| VOLIX P1800 (HW 0.3) | ✅ | ✅ | Evidencia de campo limitada; sin cualificación HIL |
| AP R1500 LITE | ✅² | 🟡³ | Experimental |
| AP S300 | ✅² | ❌ | Experimental⁶ |
| AP S700 V2.0 | ✅⁴ | 🟡⁵ | Experimental |
| Otros modelos / revisiones candidatos | ✅² | ❌ | Experimental |
| AP S500 | ❌ | ❌ | No compatible |
| Otras revisiones AP S700 | ❌ | ❌ | No compatible |

✅ Disponible · 🟡 Parcial: solo CA y CC, experimental · ❌ No disponible

🟡 CA y CC se activan por separado y están desactivadas por defecto. No se
expone ningún otro control. Consulta
[cómo activarlas y sus límites](docs/user-guide.es.md#controles-experimentales-de-ca-y-cc).

¹ Gold cubre el firmware 0.2 en las rutas observadas de adaptador local y proxy
activo; atestiguado por el operador, con exclusión del control del cargador de
coche. Otros firmwares y rutas no quedan cualificados automáticamente.

² Requiere descubrimiento Bluetooth y superar la validación activa del protocolo.

³ Solo es elegible AP R1500 LITE HW 0.1/raw `0x01`, FW 0.6/raw `0x06` de la
sesión Bluetooth actual. Este alcance experimental no tiene cualificación física
con la versión actual.

⁴ Usa notificaciones espontáneas de estado tras suscribirse a FFF1; la
integración no envía solicitudes de estado para este modelo. Se necesita una
trama de estado compatible para la telemetría y la elegibilidad de controles.

⁵ Basado en observaciones de un contributor sobre una unidad (etiqueta
AP-SS-007 / S700 V2.0), firmware desconocido y ruta de adaptador local. El proxy
no está verificado. Enviar un comando no demuestra su efecto físico.

⁶ Este proyecto no ha verificado ningún AP S300 físico. El alta sigue dependiendo
de la comprobación del protocolo y las pruebas usan tramas simuladas. V2.0 y
V3.0 son nombres de catálogo, no unidades probadas. Comentarios opcionales:
[#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609).

Los controles dependen del perfil de hardware reconocido y las comprobaciones
de seguridad en tiempo de ejecución, no del nivel de cualificación. Estos niveles
de validación de hardware son propios del proyecto, no calificaciones de calidad
de Home Assistant. Consulta la [guía detallada de compatibilidad](docs/compatibility.md)
para conocer el alcance exacto, las funciones disponibles y las limitaciones.

**¿No aparece tu modelo?**

Prueba a añadir tu estación desde Home Assistant. Los dispositivos experimentales
compatibles permiten monitorizar sin modificar la integración. El alcance exacto
de R1500 y S700 V2.0 indicados arriba pueden exponer CA y CC tras opt-in y
aceptación de riesgos; los demás controles experimentales permanecen desactivados.

**Ayúdanos a ampliar la compatibilidad**

Si tu estación tiene soporte limitado o experimental, ayúdanos a habilitar más
funciones [aportando resultados de pruebas de hardware](docs/hil-contributor-quickstart.md).
Si ya usas un control experimental de CA/CC habilitado, puedes compartir
observaciones de uso normal; no se requiere una campaña HIL formal. Si la
telemetría deja de llegar, un comando parece no surtir efecto o el estado
observado contradice la solicitud, deja de enviar comandos de salida y no lo
reintentes a ciegas. Puedes informar de forma sanitizada el modelo/revisión,
la ruta, las versiones de la integración/HA y las observaciones en
[#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)
para R1500 LITE o [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)
para S700 V2.0. Los comentarios son voluntarios y no cualifican el hardware ni
habilitan controles adicionales. La [lista opcional de observaciones](docs/user-guide.es.md#lista-opcional-de-observaciones)
incluye los pasos, cuándo parar y una plantilla de informe.

## Requisitos e instalación

<!-- BEGIN HA SUPPORT POLICY (managed by scripts/sync_ha_test_deps.py) -->
- Home Assistant **2026.12.3** es la versión seleccionada que supera la suite completa de pruebas.
- El mínimo de HACS (**2026.11.3**) es el suelo de instalación; en CI, solo la suite de HA real se ejecuta con esa versión.
- Las versiones intermedias o posteriores podrían funcionar, pero no se declaran probadas; las anteriores al mínimo quedan fuera de soporte.
<!-- END HA SUPPORT POLICY -->

- Un adaptador Bluetooth local conectable o un ESPHome Bluetooth Proxy **activo**.
  Los proxies exclusivamente pasivos no son compatibles.
- Estación encendida y dentro de un alcance Bluetooth fiable.

<!-- ha-marketplace:exclude-start -->

### Instalar desde Marketplace de Home Assistant

Recomendado para versiones de Home Assistant iguales o posteriores al mínimo de
instalación de HACS; la versión seleccionada es la que se ejecuta con la suite
completa de pruebas.

Marketplace está disponible para administradores. La primera vez que lo abras,
revisa y acepta el aviso sobre el contenido publicado por la comunidad; Home
Assistant bloqueará las instalaciones y actualizaciones hasta que lo aceptes.

1. Abre **Ajustes → Marketplace** y busca **ALLPOWERS BLE**.
2. Abre la página de su repositorio, selecciona **Instalar** y confirma.
3. Completa la configuración cuando Home Assistant abra el flujo de la
   integración. Si Marketplace indica que hace falta reiniciar antes de
   configurarla, reinicia Home Assistant primero.

Para conocer la migración de instalaciones existentes de HACS, consulta la
[guía de instalación](docs/user-guide.es.md#instalación).

<!-- ha-marketplace:exclude-end -->

## Primeros pasos

1. Enciende tu estación.
2. Abre **Ajustes → Dispositivos y servicios**.
3. Acepta el dispositivo descubierto o selecciona **Añadir integración → ALLPOWERS BLE**.
4. Selecciona tu estación si se solicita y completa la configuración.

La integración comprueba la compatibilidad Bluetooth y del protocolo antes de
completar la configuración. Una vez configurada, puedes utilizar los sensores
y controles disponibles en paneles y automatizaciones dentro de las capacidades
compatibles de tu modelo.

Consulta la [guía de usuario](docs/user-guide.es.md) para conocer las opciones
de configuración.

## Seguridad y limitaciones

> **Aviso:** No utilices esta integración como enclavamiento de seguridad para
> cargas críticas desatendidas. Una llamada de servicio completada significa
> que el comando se envió por BLE, no que se haya confirmado físicamente. Las
> [acciones confirmadas](docs/user-guide.es.md#acciones-confirmadas) opcionales
> esperan telemetría coincidente, que tampoco prueba causalidad ni tensión en
> una toma.

- Los controles requieren capacidades verificadas o un alcance experimental
  exacto y revisado, con identidad y revisiones recientes de la sesión Bluetooth actual.
- Una automatización puede llamar a los interruptores experimentales de CA/CC.
  Una llamada correcta puede indicar solo que se envió el comando; desactivarlo
  no puede revertir un comando ya enviado.
- Los estados de las entidades proceden de la telemetría del dispositivo, que
  puede quedar obsoleta o no estar disponible.
- Espera a que el estado del dispositivo coincida con el solicitado antes de
  enviar comandos dependientes. La telemetría coincidente no demuestra
  causalidad del comando.
- Las automatizaciones pueden optar por una espera acotada de telemetría con
  las [acciones confirmadas](docs/user-guide.es.md#acciones-confirmadas).
- Algunos controles son experimentales o están desactivados por defecto.

Lee las [recomendaciones de seguridad](docs/user-guide.es.md#seguridad-de-las-escrituras)
antes de activar controles o automatizaciones.

## Documentación y soporte

| Recurso | Descripción |
|---|---|
| [Guía de usuario](docs/user-guide.es.md) | Configuración, entidades y opciones |
| [User guide in English](docs/user-guide.md) | Documentación de usuario en inglés |
| [Compatibilidad](docs/compatibility.md) | Modelos y validación de hardware |
| [Resolución de problemas](docs/troubleshooting.md) | Problemas frecuentes y recuperación |
| [Reportar un fallo o compatibilidad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose) | Comunicar un problema o nuevo modelo |
| [Reportar una vulnerabilidad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new) | Comunicación privada de problemas de seguridad |

## Colaborar

Ayuda a ampliar el soporte de hardware con la [guía rápida de pruebas de hardware](docs/hil-contributor-quickstart.md).
El asistente permite recopilar, revisar y aportar evidencias de hardware sin
modificar el código de la integración.

Para desarrolladores:

- [Guía para colaboradores](CONTRIBUTING.md)
- [Documentación de desarrollo](docs/development.md)
- [Arquitectura del sistema](docs/architecture/README.md)
- [Documentación del protocolo BLE](docs/protocol.md)

Los mantenedores preparan las actualizaciones de la versión base de Home Assistant
mediante el flujo de Actions. Su campo opcional de supersesión crea una propuesta
separada con una rama versionada y conserva la PR anterior con sus commits. Revisa
y traslada manualmente los cambios humanos pertinentes antes de fusionarla; consulta
la [guía de desarrollo](docs/development.md).

## Licencia

Integración personalizada independiente, mantenida por la comunidad, sin
afiliación con ALLPOWERS. No forma parte de Home Assistant Core ni recibe su
soporte.

Publicada bajo la [licencia MIT](LICENSE).
