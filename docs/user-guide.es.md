# Guía de usuario de ALLPOWERS BLE

Esta guía reúne los detalles de instalación, uso, seguridad y recuperación de la integración. Para una introducción rápida, consulta el [README en español](../README.es.md) o el [README en inglés](../README.md).

## Contenido

- [Compatibilidad](#compatibilidad)
- [Requisitos](#requisitos)
- [Instalación](#instalación)
- [Bluetooth Proxy](#bluetooth-proxy)
- [Límite de confianza BLE](#límite-de-confianza-ble)
- [Entidades](#entidades)
- [Seguridad de las escrituras](#seguridad-de-las-escrituras)
- [Controles experimentales de CA y CC](#controles-experimentales-de-ca-y-cc)
- [Acciones confirmadas](#acciones-confirmadas)
- [Ejemplos de automatización conservadora](#ejemplos-de-automatización-conservadora)
- [Retirada y recuperación](#retirada-y-recuperación)
- [Contrato de comunicación y clase IoT](#contrato-de-comunicación-y-clase-iot)
- [Opciones](#opciones)
- [Reconfiguración de la entrada](#reconfiguración-de-la-entrada)
- [Idiomas](#idiomas)
- [Diagnósticos](#diagnósticos)
- [Repairs de Home Assistant](#repairs-de-home-assistant)

## Compatibilidad

| Modelo o anuncio | Estado | Observaciones |
|---|---:|---|
| Identidad canónica R600 reconocida por la integración con firma de revisión (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Perfil de código verificado; HIL Gold para firmware `0.2` en las rutas observadas `local_adapter` y `active_proxy` (`operator_attested`) | Objetivo principal de desarrollo y protocolo. Gold excluye `car_charger`, desactivado de forma segura durante la cualificación y aún sin verificar. Estos niveles acotados no cualifican otro firmware o ruta ni conceden autorización de escritura; consulta el [alcance](compatibility.md#write-authorization-and-hardware-support-tiers). |
| Candidato R600 detectado con identidad no reconocida (por ejemplo, `R6000` o `AP R1500`) | Experimental de solo lectura | La coincidencia amplia de discovery por sí sola no concede identidad verificada ni capacidades de escritura. |
| Identidad canónica VOLIX P1800 con firma de revisión (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Perfil de código verificado; HIL física sin calificar | Utiliza el perfil de protocolo R600. El PR #183 reporta una unidad con firmware `0xF1`, sin ruta observada ni resultados por control; el firmware no es una lista de autorización en tiempo de ejecución. |
| Candidato VOLIX P1800 detectado con identidad o revisión no reconocida | Experimental de solo lectura | La coincidencia de discovery por sí sola no concede identidad verificada ni capacidades de escritura. |
| AP S300 y unidades similares `AP S*` | Experimental de solo lectura | Solo se aceptan tras una prueba activa GATT y de protocolo. Se exponen entidades de telemetría, pero no controles de escritura. No se ha verificado ningún AP S300 físico; las pruebas usan tramas simuladas y V2.0/V3.0 son nombres de catálogo, no unidades probadas. Consulta [#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609). |
| AP R1500 LITE, hardware `0.1` (raw `0x01`) y firmware `0.6` (raw `0x06`) | Experimental | Telemetría y controles separados de CA y CC, desactivados por defecto. Sin validación física. Consulta [Controles experimentales de CA y CC](#controles-experimentales-de-ca-y-cc). |
| AP R1500 LITE con otro hardware o firmware, o sin identificar | Experimental de solo lectura | Solo telemetría. |
| AP S700 V2.0 | Telemetría experimental pasiva; opt-ins CA/CC | El estado llega espontáneamente tras suscribirse a las notificaciones. Para autorizar salidas se requiere la identidad exacta S700 V2.0 y una trama reciente con el bit base `0x08` activo y sin bits de estado desconocidos. No se requieren versiones de hardware ni firmware. Una unidad comunicada por un colaborador, firmware desconocido y ruta de adaptador local; el proxy no está verificado. |
| AP S500 / otras revisiones AP S700 | Rechazado | Revisión de protocolo distinta o S700 no compatible. |
| Anuncio genérico `ALLPOWERS*` o servicio FFF0 | Experimental de solo lectura | La configuración continúa únicamente si la validación de protocolo termina correctamente. Se expone telemetría, pero no controles de escritura. |

Consulta [Compatibilidad](compatibility.md) antes de declarar compatible otro
modelo.

Para cualificar hardware real, sigue la [guía de cualificación HIL](hil-qualification.md).

## Requisitos

<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->
- Home Assistant **2026.12.3** es la versión seleccionada que supera la suite completa de pruebas.
- El mínimo de HACS (**2026.11.3**) es el suelo de instalación; en CI, solo la suite de HA real se ejecuta con esa versión.
- Las versiones intermedias o posteriores podrían funcionar, pero no se declaran probadas; las anteriores al mínimo quedan fuera de soporte.
<!-- END HA SUPPORT BASELINE -->

- Marketplace (integrado en Home Assistant 2026.11 y posteriores) para el método
  de instalación recomendado.
- Una ruta Bluetooth conectable:
  - adaptador Bluetooth disponible para Home Assistant, o
  - ESPHome Bluetooth Proxy con conexiones activas habilitadas.
- Estación encendida y con una señal BLE estable.

Un proxy exclusivamente pasivo puede detectar el anuncio, pero no mantener la
conexión GATT necesaria.

## Instalación

### Marketplace (recomendado, Home Assistant 2026.11+)

Home Assistant 2026.11 sustituyó la integración HACS instalada por separado por
Marketplace, que viene integrado. HACS ya no se instala por separado en las
versiones compatibles. Solo los administradores pueden abrir Marketplace. La
primera vez, revisa y acepta su aviso sobre contenido publicado por la comunidad.
Home Assistant bloquea las instalaciones y actualizaciones de Marketplace hasta
que lo aceptes. No hace falta una cuenta de GitHub para instalar desde el
catálogo; sí para añadir un repositorio personalizado.

1. Abre **Ajustes → Marketplace** y busca **ALLPOWERS BLE**.
2. Abre la página de su repositorio, selecciona **Instalar**, revisa el aviso
   sobre contenido comunitario y confirma.
3. Si Marketplace indica que hace falta reiniciar antes de la configuración,
   reinicia Home Assistant primero. De lo contrario, completa la configuración
   cuando Home Assistant abra el flujo de la integración. Si lo cierras, abre
   **Ajustes → Dispositivos y servicios** y acepta el descubrimiento o selecciona
   **Añadir integración → ALLPOWERS BLE**.

### Instalaciones existentes de HACS

Home Assistant migra el contenido instalado con HACS a Marketplace en el primer
arranque después de actualizar a 2026.11 o posterior, y elimina la integración
HACS antigua y sus archivos. Las integraciones instaladas permanecen; los
repositorios personalizados y sus entidades de actualización también se
conservan. Un repositorio personalizado sin archivo `hacs.json` permanece
instalado, pero Marketplace no puede actualizarlo. No elimines ni reinstales
ALLPOWERS BLE por aparecer en el catálogo o por la migración. Consulta las
[notas oficiales sobre la migración a
Marketplace](https://www.home-assistant.io/integrations/marketplace/#coming-from-hacs)
para conocer otros cambios de HACS. Las versiones de Home Assistant anteriores
al mínimo de HACS indicado arriba quedan fuera de la política del proyecto.

### Alternativa mediante repositorio personalizado (opcional)

ALLPOWERS BLE está incluido en el catálogo de Marketplace. Si aún no aparece,
elimina los filtros de búsqueda y espera a que se actualice el catálogo. Si
sigue sin aparecer, puedes añadir el repositorio directamente como alternativa.

#### Repositorio personalizado en Marketplace

1. Abre **Ajustes → Marketplace** y selecciona **Añadir desde enlace**.
2. Conecta GitHub si se solicita; es necesario para añadir repositorios
   personalizados.
3. Introduce `https://github.com/dedalodaelus/home-assistant-allpowers-ble` y
   selecciona **Añadir**. Elige **Integración** si se solicita el tipo.
4. Sigue los pasos de instalación mediante Marketplace indicados arriba.

### Instalación manual

Copia únicamente este directorio en la configuración de Home Assistant:

```text
custom_components/allpowers_ble/
```

Reinicia Home Assistant y añade la integración desde **Dispositivos y servicios**.

## Bluetooth Proxy

Configuración mínima habitual en ESPHome:

```yaml
esp32_ble_tracker:

bluetooth_proxy:
  active: true
```

Home Assistant elige la mejor ruta conectable disponible. En cada reconexión, la
integración vuelve a resolver el adaptador o proxy y no queda fijada de forma
permanente a uno concreto.

## Límite de confianza BLE

- Home Assistant decide quién puede enviar comandos: los usuarios que pueden controlar las entidades y las automatizaciones o scripts. Esto incluye el uso remoto si has configurado el acceso remoto;
- las capacidades usan una identidad de modelo observada por BLE y guardada separada del nombre visible y del título editable; los placeholders y las entradas sintéticas de reconfiguración no pueden establecerla ni reemplazarla;
- las entradas antiguas solo migran nombres que reconocen una familia, pero su historial no permite demostrar que ese nombre nunca se editó; las escrituras también requieren ajustes de revisión de hardware coincidentes recibidos en la sesión GATT actual;
- una observación posterior de una familia contradictoria se guarda como degradación conservadora para no perderla al reiniciar;
- el nombre del modelo, el UUID del servicio y las versiones de hardware y firmware comunicadas identifican un protocolo compatible. No demuestran que la estación sea auténtica, porque otro dispositivo Bluetooth podría imitarlos;
- la suma de comprobación XOR detecta algunos errores accidentales. No indica quién envió un mensaje;
- la telemetría reciente de la misma sesión evita crear un comando a partir de un estado antiguo. No protege frente a mensajes Bluetooth capturados y reenviados;
- la integración no solicita emparejamiento ni vinculación Bluetooth y no comprueba si el enlace está cifrado;
- el alcance BLE limita quién puede llegar a la estación por radio, pero el acceso cercano sigue siendo parte del riesgo y estar cerca no demuestra la identidad;
- los proxies ESPHome son relés de transporte y deben gestionarse como infraestructura local de confianza;
- la integración no necesita cuenta ni credenciales de la nube de ALLPOWERS. La herramienta HIL para desarrolladores, que es independiente, sí necesita un token de acceso de Home Assistant.

Consulta los detalles en la [política de seguridad](../SECURITY.md#ble-trust-model-and-authentication-boundaries) (en inglés).

No uses esta integración como enclavamiento duro de seguridad para cargas críticas desatendidas.

## Entidades

| Plataforma | Entidades |
|---|---|
| Sensor | Batería, potencia de entrada, potencia de salida, tiempo restante, RSSI, versiones, reconexiones, errores de protocolo y reinicios del watchdog |
| Sensor binario | Conectado, telemetría disponible, ajustes disponibles, entrada activa, salida activa y estado de salidas |
| Interruptor | Salida CA, salida CC, luz, modo ECO y cargador de coche experimental |
| Selector | Modo de trabajo y tiempo de apagado ECO |
| Botón | Actualizar estado, reconectar y enviar keepalive de ajustes |
| Número | Intervalo de estado e intervalo de keepalive |

Los valores y controles pasan a no disponibles cuando la información necesaria
está obsoleta. Así se evita mostrar como actual un estado antiguo o construir una
escritura a partir de datos de una sesión anterior.

Los perfiles experimentales solo ofrecen telemetría, salvo los controles de CA/CC
con opt-in independiente para alcances elegibles de R1500 LITE y S700 V2.0. Para
S700 V2.0, el botón Actualizar estado no está disponible porque el perfil usa
notificaciones espontáneas y la integración no envía solicitudes de estado.
Los contadores de diagnóstico son valores de sesión y no exponen una clase de
estado para estadísticas de largo plazo.

## Seguridad de las escrituras

El protocolo agrupa varios controles dentro de los mismos campos de bits. Para no
modificar accidentalmente otra salida, la integración aplica estas reglas:

1. Los cambios de CA, CC y luz requieren un estado reciente y envían un comando
   combinado que conserva las demás salidas.
   La preservación solo está garantizada para estados de salida documentados;
   no se afirma seguridad para semánticas no documentadas del comando de salida.
2. ECO, modo de trabajo, cargador de coche y temporizador requieren ajustes
   recientes y conservan todos los bits no relacionados.
3. Cada escritura publica una transacción versionada antes de esperar a GATT.
   Otra escritura del mismo grupo requiere una notificación posterior y
   coincidente de la misma sesión. Los comandos dependientes se rechazan, no se
   encolan, mientras la confirmación esté pendiente; el objetivo solicitado nunca
   se utiliza como instantánea para otra escritura.
4. Las transacciones pendientes y la frescura se invalidan al desconectar o
   iniciar otra sesión GATT.
5. El cliente BLE aplica capacidades de escritura por perfil y revisión en el
   borde de transporte para salidas, ajustes y keepalive de ajustes.
6. Si no existe una instantánea segura o el perfil activo no autoriza la
   operación, la escritura se rechaza en vez de adivinar.

Cualquier garantía futura de seguridad en escritura debe apoyarse en evidencia
capturada del hardware objetivo y en pruebas de regresión equivalentes.

La finalización de las acciones estándar de interruptor y selector significa
envío al transporte, no confirmación física. Las acciones confirmadas devuelven
un resultado tras observar convergencia validada; esto no prueba causalidad del
comando. Las entidades solo cambian de estado mediante telemetría del dispositivo.
Una notificación coincidente demuestra convergencia observada, no causalidad del
comando: el protocolo no tiene identificadores de transacción. Se registran las
notificaciones recibidas durante la espera GATT, pero un error o una cancelación
bloquea el grupo hasta recibir otra instantánea segura. El tiempo de confirmación
agotado también exige una instantánea nueva, no reutilizar datos en caché.
La confirmación de salidas tiene un plazo interno independiente de 30 s; los
ajustes y su keepalive usan 60 s. El plazo empieza cuando GATT confirma la
escritura. Estos valores son provisionales hasta medirlos en un R600 físico por
el adaptador local y el proxy ESPHome. Un paquete válido tardío puede ser la
nueva base de estado, pero no confirma el comando vencido. El vencimiento no
reenvía el comando y las escrituras dependientes esperan telemetría nueva válida.

Las automatizaciones secuenciales deben esperar al estado coincidente antes de
modificar otra salida o ajuste. El keepalive nunca reenvía un objetivo pendiente:
el manual se rechaza mientras esté pendiente. El mantenimiento automático renueva
la sesión BLE si los ajustes siguen sin ser seguros al siguiente intervalo, en
vez de esperar indefinidamente que una petición de estado produzca ajustes. La
nueva sesión necesita un `0x03` reciente antes de escribir ajustes; no se reenvían
objetivos en caché. Si solo llegan `0x01` incluso tras reconectar, los controles de
ajustes siguen no disponibles y la recuperación se espacia por el intervalo de
keepalive. Esto no garantiza evitar el corte físico por inactividad. La respuesta
`0x03` aún no está cualificada en hardware R600 físico; las simulaciones no
demuestran una corrección física.

Los comandos que ya coinciden con una instantánea reciente y validada no envían
tramas ni crean transacciones. Todos los guards siguen activos, incluso con
transacciones pendientes o ambiguas. El keepalive explícito sí envía una trama.

Consulta [Arquitectura](architecture/README.md) y [Protocolo](protocol.md).

## Controles experimentales de CA y CC

Algunas estaciones pueden ofrecer interruptores de CA y CC antes de que esos
controles estén validados físicamente. Cada interruptor no aparece entre las
entidades hasta que lo activas. El acceso experimental no es una validación de
hardware ni un nivel Bronze, Silver o Gold. Consulta
[Compatibilidad](compatibility.md#experimental-access-is-not-qualification) (en inglés).

### Qué estaciones son elegibles

| Estación | Controles de CA y CC en esta versión |
|---|---|
| AP R1500 LITE, hardware `0.1` (raw `0x01`) y firmware `0.6` (raw `0x06`) | Disponibles. Una opción para CA y otra para CC, ambas desactivadas por defecto. |
| AP R1500 LITE con otro hardware o firmware, o sin identificar | No disponibles. Solo telemetría. |
| AP S700 V2.0 | Disponibles tras identidad exacta y una trama de estado reciente con el bit base `0x08` activo y sin bits desconocidos. Opt-ins CA y CC independientes y desactivados por defecto. No se requieren versiones de hardware/firmware. |
| AP S300 | No disponibles. Solo telemetría. |

Para AP R1500 LITE, la estación debe comunicar hardware `0.1`/raw `0x01` y
firmware `0.6`/raw `0x06` en la sesión Bluetooth actual. Para S700 V2.0 se
requieren la identidad exacta y una trama de estado reciente con el bit base
`0x08` activo y sin bits desconocidos; no se comunican ni requieren versiones
de hardware o firmware. Una etiqueta del producto o datos obsoletos no bastan.

Puedes usar un adaptador Bluetooth local o un proxy ESPHome activo. Cambiar de ruta
no anula tu elección. El informe de R1500 LITE usó solo un proxy ESPHome, así que el
adaptador local está permitido, pero no se ha probado físicamente. El informe S700
usó un adaptador local; el comportamiento con proxy no está verificado. La
integración no envía solicitudes de estado al S700 V2.0 y espera notificaciones
espontáneas.

La luz, el modo ECO, el modo de trabajo, el tiempo de apagado ECO, el cargador de
coche y el keepalive de ajustes siguen bloqueados en R1500 LITE, aunque actives sus
opciones generales.

### Antes de activar un control

> **Aviso:** La alimentación de CA o CC puede conectarse o cortarse de forma
> inesperada, y un comando puede no tener efecto. No uses nunca estos controles para
> cargas médicas, de seguridad u otras cargas críticas.

- Desconecta las cargas importantes. Prueba primero sin carga o con una no crítica.
- Quédate junto a la estación para poder usar sus botones.
- Alimenta Home Assistant y el proxy Bluetooth desde otra fuente. Si dependen de la
  estación, apagar CA también puede cortar la conexión Bluetooth.
- Comprueba que la telemetría es actual y coincide con la pantalla de la estación.
- Cierra la aplicación de ALLPOWERS. Según el informe de R1500 LITE, la estación solo
  admite una conexión Bluetooth.
- Pausa las automatizaciones que puedan usar los nuevos interruptores hasta que los
  hayas probado a mano.

### Activar un control

1. Abre **Ajustes → Dispositivos y servicios → ALLPOWERS BLE** y selecciona
   **Configurar** en tu estación.
2. Despliega **Controles experimentales**.
3. Marca **Activar el control experimental de salida CA**, **Activar el control
   experimental de salida CC** o ambos. Activa solo lo que necesites.
4. Marca **Entiendo y acepto los riesgos del control experimental** y envía el
   formulario.

![Formulario de opciones de Home Assistant en inglés, con la sección Experimental controls abierta. Las opciones separadas de CA y CC y la aceptación de riesgos están desactivadas.](assets/home-assistant/experimental-ac-dc-options.png)

*Solo interfaz de prueba: es el formulario real de Home Assistant, en inglés, con una
AP R1500 LITE simulada y sin estación física. No demuestra detección, control ni
validación del hardware. AP S700 V2.0 usa las mismas opciones.*

Las opciones aparecen sin reiniciar cuando el alcance es elegible. R1500 LITE
requiere que los datos de hardware y firmware coincidan en la sesión Bluetooth
actual. S700 V2.0 requiere su identidad exacta y una trama de estado compatible y
reciente, con el bit base `0x08` activo y sin bits desconocidos. Si la estación está
desconectada o faltan datos recientes de la sesión, las opciones no están
disponibles. Un opt-in guardado permanece visible para que puedas retirarlo aunque
el alcance ya no sea elegible.

Tu elección se guarda para esta estación y se conserva tras reinicios y
reconexiones. Si una versión posterior cambia el alcance revisado, el control queda
bloqueado hasta que vuelvas a aceptar los riesgos.

### Desactivar un control

1. Deja la salida en el estado que quieras.
2. Abre las mismas opciones, desmarca CA o CC y envía el formulario.
3. Quita el interruptor de tus automatizaciones y paneles.

El cambio se aplica de inmediato y el interruptor pasa a no disponible. Un comando
que siga en espera no se envía. La otra salida conserva su propia opción. Desactivar
un control no cambia la salida ni deshace un comando ya enviado.

### Qué significa que una acción se complete

- Una acción completada puede significar solo que el comando se envió por Bluetooth.
  No confirma que la estación lo haya aplicado.
- El interruptor cambia solo cuando la estación comunica un estado nuevo. Espera a
  ese estado antes de enviar otro comando. La integración no reenvía comandos.
- Un estado comunicado no demuestra que haya tensión en la toma. R1500 LITE no tiene
  luz y aun así comunica un estado de luz.
- Si el estado no cambia, contradice lo que pediste o la telemetría se detiene, no
  repitas el comando. Revisa la propia estación y espera a tener telemetría actual.
- Un control activado es un interruptor normal de Home Assistant. Las
  automatizaciones, los scripts y los usuarios que pueden controlarlo pueden usarlo
  en cualquier momento, aunque no haya nadie junto a la estación. El aviso no lo
  impide.

La integración rechaza comandos de salida si el estado está obsoleto, hay un
comando de salida anterior sin resolver o los indicadores de estado son
desconocidos. R1500 LITE también requiere que los valores de hardware y firmware
de la sesión actual coincidan con el alcance revisado. S700 V2.0 no comunica ni
requiere esas versiones; sus comprobaciones exigen identidad exacta y estado
compatible reciente, con el bit base `0x08` activo y sin bits desconocidos.

### Evidencia y límites conocidos

Los dos informes proceden de colaboradores de la comunidad. No son pruebas de la
versión actual de esta integración y no cualifican ningún hardware.

**AP R1500 LITE ([#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)).**
Una estación con hardware `0.1` y firmware `0.6`, un proxy ESPHome y una versión
anterior de la integración modificada localmente.

- La estación comunicó el apagado y el encendido de CA y CC.
- El efecto físico solo se observó de forma indirecta y para el apagado de CA: el
  proxy alimentado por la estación se quedó sin corriente.
- Tras reiniciar la estación, esta dejó de responder unos 20 segundos después de
  cambios de ajustes y de un comando de CC, hasta que la integración reconectó.
- Una acción de apagar CA se completó en Home Assistant, pero CA siguió encendida. La
  misma acción funcionó tras reconectar.
- Se desconoce la causa del silencio y del comando perdido.

**AP S700 V2.0 ([#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)).**
Una estación, un adaptador Bluetooth local y un cliente distinto.

- El colaborador vio encenderse y apagarse CA y CC a 50 Hz y sin carga.
- Se desconoce la versión de firmware. "AP-SS-007" es un número de modelo de la
  etiqueta del producto, no una versión comunicada por Bluetooth.
- La estación envió telemetría sin que se le pidiera. Sus mensajes usan la misma suma
  de comprobación XOR que R600, lo que corrige la primera descripción del informe,
  pero los indicadores ocupan otras posiciones. No se pueden reutilizar los comandos
  de R600.
- En esta versión, S700 V2.0 ofrece telemetría pasiva y opt-ins de CA/CC separados.
  No envía solicitudes de estado. Para autorizar una salida, exige identidad exacta
  y estado reciente con el bit base `0x08` activo y sin bits desconocidos. El firmware
  no está disponible y el proxy no se ha verificado. No se afirma cualificación
  física de esta versión.

Para compartir tus observaciones, usa la
[lista opcional de observaciones](#lista-opcional-de-observaciones).

### Lista opcional de observaciones

Si ya usas uno de estos controles, puedes comprobarlo una vez y contarnos qué has
visto. Es voluntario y puedes parar en cualquier momento. No necesitas Git, Python ni
una campaña HIL. Tu informe no cualifica hardware ni activa más controles, y puedes
seguir usando el control sin enviarlo.

Este proyecto no tiene resultados de pruebas físicas de la versión actual de estos
controles en ninguno de los dos modelos. Ningún informe cubre un AP R1500 LITE con un
adaptador Bluetooth local. Ningún informe cubre un AP S700 V2.0 con un proxy ESPHome o
con una carga conectada, ni el encendido y apagado de CA y CC a 60 Hz en ese modelo.
Consulta [Evidencia y límites conocidos](#evidencia-y-límites-conocidos).

#### Antes de empezar la comprobación

- Sigue [Antes de activar un control](#antes-de-activar-un-control): sin cargas
  críticas, con una persona junto a la estación, las automatizaciones en pausa, y Home
  Assistant y el equipo Bluetooth alimentados desde otra fuente.
- Elige un solo control, CA o CC. No toques la otra salida.
- Comprueba que **Telemetría disponible** está activa y que Home Assistant y la pantalla
  de la estación muestran los mismos estados de salida.
- Apunta el estado inicial de las dos salidas.
- Asegúrate de que puedes cambiar la salida con los botones de la estación.

Si no puedes cumplir alguna de estas condiciones, no hagas la comprobación.

#### Comprobar un control

1. En Home Assistant, cambia la salida al estado contrario al inicial. Envía la acción
   una sola vez.
2. Observa la estación y Home Assistant durante un minuto como máximo. Apunta por
   separado:
   - si Home Assistant completó la acción o mostró un error;
   - si el interruptor llegó al estado solicitado y cuántos segundos tardó, más o menos;
   - qué viste en la pantalla de la estación o en una carga no crítica conectada;
   - si cambió la otra salida.
3. Si todo coincidió, devuelve la salida a su estado inicial, una sola vez, y apunta los
   mismos datos. Las dos acciones cubren el encendido y el apagado.
4. Comprueba en la estación que las dos salidas han vuelto a su estado inicial.

Para comprobar el otro control, vuelve a empezar desde el principio. El minuto es un
límite de esta comprobación, no una especificación de la estación. Si solicitas un estado
que la estación ya comunica, la integración no envía ningún comando, así que no sirve como
prueba.

#### Cuándo parar

Deja de enviar comandos desde Home Assistant si:

- Home Assistant muestra un error;
- el interruptor no llega al estado solicitado en un minuto o vuelve al anterior;
- la estación y Home Assistant muestran estados distintos;
- cambia la otra salida;
- la telemetría se detiene, o la estación se desconecta o se reconecta;
- ocurre cualquier otra cosa inesperada, como un código de fallo.

No repitas el comando, aunque el mensaje de error sugiera reintentarlo. El primero puede
haber tenido efecto. Usa los botones de la estación para recuperar el estado inicial y
confírmalo en su pantalla. Si notas calor, humo o un olor o ruido extraño, ponte a salvo y
sigue las instrucciones del fabricante.

No reinicies la estación, cortes el Bluetooth ni repitas la comprobación para reproducir un
problema. Una sola observación incompleta también es útil.

#### Qué demuestra cada observación

| Observación | Qué demuestra | Qué no demuestra |
|---|---|---|
| La acción se completó en Home Assistant | La acción se aceptó; puede haberse enviado un comando por Bluetooth | Que la estación lo aplicara |
| El interruptor llegó al estado solicitado | La telemetría nueva de la estación comunica ese estado | Que tu comando lo causara o que haya tensión en la salida |
| Viste encenderse o apagarse una carga conectada | El efecto físico en esa estación y en esa comprobación | Que otras estaciones, versiones de firmware, rutas Bluetooth o cargas se comporten igual |

Nada de esto es una cualificación HIL. Ese es un proceso aparte, con revisión, para un
modelo, una revisión, un firmware y una ruta exactos.

#### Compartir lo que has visto

Publica tu informe en uno de estos sitios:

- AP R1500 LITE: [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)
- AP S700 V2.0: [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)
- Otro modelo o revisión, o un informe aparte:
  [formulario de compatibilidad](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new?template=compatibility_report.yml)
  (en inglés)

Copia esta plantilla. Escribe `desconocido` en lugar de suponer un dato y no copies
versiones de esta guía. AP S700 V2.0 no comunica su versión de hardware ni de firmware.

```text
Modelo de la etiqueta:
Hardware / firmware que muestra Home Assistant:
Versión de la integración (añade el commit o los cambios locales si no es una publicada):
Versión de Home Assistant:
Ruta Bluetooth: adaptador local / proxy ESPHome / desconocida
Control comprobado: CA / CC
Estado inicial: CA encendida/apagada, CC encendida/apagada
Carga conectada: ninguna / tipo
Estación reiniciada poco antes de la comprobación: sí / no / desconocido

Primera acción: ENCENDER / APAGAR
- Home Assistant: completada / mensaje de error
- El interruptor llegó al estado solicitado: sí, en unos __ segundos / no
- Visto en la pantalla o la carga: qué ocurrió / no observado
- Cambió la otra salida: sí / no

Segunda acción: ENCENDER / APAGAR / no enviada
- Home Assistant: completada / mensaje de error
- El interruptor llegó al estado solicitado: sí, en unos __ segundos / no
- Visto en la pantalla o la carga: qué ocurrió / no observado
- Cambió la otra salida: sí / no

Silencio de telemetría, desconexión o reconexión: ninguno / qué ocurrió
Parada anticipada: no / motivo
Estado final y cómo lo recuperaste: Home Assistant / botones de la estación / sin recuperar
```

Las issues son públicas. La integración no sube nada, así que tú decides qué publicas, y
basta con la plantilla de texto. Quita direcciones Bluetooth, números de serie,
credenciales, nombres de red, ubicaciones, datos personales y horas exactas. Los
diagnósticos descargados ocultan las direcciones Bluetooth y los nombres de dispositivo,
pero incluyen las horas de conexión. Los registros pueden contener la dirección Bluetooth.
Revisa cada archivo, captura y foto antes de adjuntarlos.

## Acciones confirmadas

Las acciones opcionales `allpowers_ble.set_switch_and_confirm` y
`allpowers_ble.select_option_and_confirm` esperan telemetría validada de la
sesión GATT actual. La respuesta por entidad es
`{"outcome": "confirmed"}` tras observar un estado coincidente más reciente,
o `{"outcome": "already_satisfied"}` si el estado reciente ya coincide y no
se necesita escribir. El retorno correcto de GATT por sí solo nunca confirma
la acción.

Las acciones de salida cubren los interruptores de CA, CC y luz. Las acciones
de ajustes cubren ECO, cargador de coche, modo de trabajo y temporizador ECO,
sujetas a las mismas guardas de capacidad, vigencia, semántica y autorización
que los controles normales. Cada llamada debe tener una sola entidad de destino.
CA, CC y luz comparten un grupo de protocolo, por lo que se rechaza un segundo
comando de salida mientras el primero está pendiente; las acciones secuenciales
funcionan cuando se observa la primera. Los controles de ajustes también
comparten su grupo.

| Error | Significado |
|---|---|
| `confirmation_timeout` | No llegó telemetría coincidente en 30 segundos para salidas o 60 segundos para ajustes. |
| `confirmation_contradicted` | La telemetría válida y posterior discrepó; la acción esperó hasta vencer el plazo. |
| `confirmation_disconnected` | Terminó la sesión mientras el resultado del comando era incierto. |
| `confirmation_send_failed` | Falló el envío GATT después de que el comando pudo haber llegado a la estación. |
| Otros errores de comando | Una guarda rechazó la operación antes de transmitirla. |

En los cuatro resultados inciertos, es posible que el comando se haya aplicado.
Revisa el estado de la entidad y de la estación antes de repetirlo. Estas
acciones requieren una variable de respuesta. Usa una sola entidad de destino
por llamada. Si se proporcionan varias, Home Assistant puede omitir las que no
estén disponibles de la respuesta sin fallar toda la llamada; contempla
respuestas parciales. Con un solo destino, una entidad no disponible causa un
error y no se ejecuta el siguiente paso de la automatización.

La convergencia observada no demuestra que este comando haya causado el estado
ni prueba que haya tensión en una toma. El protocolo no incluye un ID de
transacción de comando. Los plazos siguen siendo provisionales hasta observar
tiempos físicos con el adaptador local y un proxy ESPHome activo.

```yaml
sequence:
  - action: allpowers_ble.set_switch_and_confirm
    target:
      entity_id: switch.replace_me_ac_output
    data:
      enabled: true
    response_variable: ac_result
  - action: allpowers_ble.set_switch_and_confirm
    target:
      entity_id: switch.replace_me_dc_output
    data:
      enabled: true
    response_variable: dc_result
```

Cada llamada anterior se dirige a un solo interruptor. La segunda solo se
ejecuta después de que la acción de CA termina con un resultado observado.

## Ejemplos de automatización conservadora

Usa automatizaciones que fallen de forma segura cuando la telemetría esté obsoleta
o no disponible, y evita el control autónomo de cargas críticas.

### Antes de copiar un ejemplo

Los ejemplos usan identificadores de entidad ficticios que contienen `replace_me`. Home
Assistant crea los reales a partir del nombre de la estación, el idioma y las entradas
anteriores de su registro, así que cambian entre instalaciones y entre estaciones.

1. Abre **Ajustes → Dispositivos y servicios → ALLPOWERS BLE** y selecciona tu estación.
2. Busca **Telemetría disponible** entre las entidades de diagnóstico. Está desactivada
   por defecto: abre su configuración, actívala y espera a que Home Assistant recargue la
   integración.
3. Abre la configuración de cada entidad de la tabla, copia su identificador y sustituye
   el ficticio en todo el ejemplo. Repítelo para cada estación.

| Identificador ficticio | Entidad | Activada por defecto | Ejemplo |
|---|---|---|---|
| `binary_sensor.replace_me_telemetry_available` | Telemetría disponible | No | 1 y 2 |
| `sensor.replace_me_battery` | Batería | Sí | 2 |
| `switch.replace_me_ac_output` | Salida CA (el interruptor, no el sensor binario) | Sí, si tu modelo ofrece este control | 2 |
| `input_button.replace_me_ac_request` | Un ayudante de tipo botón que creas tú | No aplicable | 2 |

Si un identificador es incorrecto o su entidad está desactivada, Home Assistant puede
cargar la automatización sin mostrar un error, pero el ejemplo 1 nunca notifica y el
ejemplo 2 nunca envía un comando. En los modelos experimentales, el interruptor de CA
solo aparece después de [activar el control](#controles-experimentales-de-ca-y-cc).

### Qué indica cada estado

| Qué ves | Qué significa | Qué no significa |
|---|---|---|
| **Conectado** está encendido | La conexión Bluetooth está abierta. | Que la estación haya enviado datos válidos. |
| **Telemetría disponible** está encendida | Ha llegado un mensaje de estado reciente en esta conexión. | Que se permitan comandos. |
| El interruptor de CA está disponible | La telemetría es reciente y la integración permite este control en tu estación. | Que el siguiente comando se vaya a aceptar. |
| La acción termina sin error | Home Assistant ha terminado de procesar la acción. | Que se haya enviado un comando ni que la salida haya cambiado. |
| El interruptor de CA pasa a encendido | La estación ha comunicado que CA está encendida. | Que haya tensión en la toma. |

Los controles de salida y ajustes muestran el atributo `command_readiness`. Su valor
es `ready` o un motivo como `confirmation_pending`, `ambiguous_state`,
`stale_telemetry` o `unsupported_capability`. Es una observación puntual, no una
reserva: la estación o la conexión puede cambiar antes de ejecutar el comando, y la
integración vuelve a comprobar sus condiciones de seguridad. El atributo se omite si la entidad no está
disponible. Un trigger de estado sin filtros `from`, `to` ni `attribute` también se
activa cuando cambia este atributo. Home Assistant omite un interruptor no disponible,
y la integración no envía nada si la salida ya tiene el estado solicitado.

No reintentes automáticamente tras un error ni cuando el estado no cambie. Revisa antes
la estación y espera a tener telemetría actual. Consulta
[Seguridad de las escrituras](#seguridad-de-las-escrituras).

### Ejemplo 1: notificar cuando se detiene la telemetría

Este ejemplo solo crea una notificación. Nunca envía un comando a la estación.

```yaml
automation:
  - alias: allpowers_telemetry_unavailable
    triggers:
      - trigger: state
        entity_id: binary_sensor.replace_me_telemetry_available
        to: "off"
        for: "00:01:00"
    actions:
      - action: persistent_notification.create
        data:
          title: Telemetría ALLPOWERS no disponible
          message: Revisa ruta BLE, disponibilidad del proxy y estado de la estación.
```

Notifica cuando **Telemetría disponible** lleva un minuto apagada. Si la telemetría vuelve
antes, no hay notificación. Tampoco notifica cuando la propia entidad está en
`unavailable`, por ejemplo porque la integración no está cargada, ni cuando la entidad
está desactivada.

### Ejemplo 2: encender CA al pulsar un botón

Este ejemplo solo envía un comando después de que alguien pulse un botón. Una estación
que se reconecta no enciende CA. Úsalo solo con una carga no crítica que sea seguro
alimentar, y asegúrate de que solo puedan pulsar el botón las personas autorizadas.

Crea primero el botón: abre **Ajustes → Dispositivos y servicios → Ayudantes**, selecciona
**Crear ayudante → Botón** y copia su identificador de entidad.

```yaml
automation:
  - alias: allpowers_enable_ac_on_request
    triggers:
      - trigger: button.pressed
        target:
          entity_id: input_button.replace_me_ac_request
    conditions:
      - condition: state
        entity_id: binary_sensor.replace_me_telemetry_available
        state: "on"
      - condition: numeric_state
        entity_id: sensor.replace_me_battery
        above: 40
      - condition: state
        entity_id: switch.replace_me_ac_output
        state: "off"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.replace_me_ac_output
```

Cada pulsación se comprueba una sola vez. Si la telemetría no está disponible, la batería
está al 40 % o menos, o el interruptor de CA no está apagado, la pulsación se descarta. No
se guarda para después, así que CA no se enciende cuando vuelve la telemetría. Tras pulsar,
espera a que el interruptor de CA comunique el nuevo estado y comprueba la propia carga.

Cualquier automatización o script que pueda pulsar el botón también puede iniciar este
ejemplo. No lo pulses desde un disparador que reaccione a la conexión de la estación.

Prueba siempre estas automatizaciones manualmente con cargas no críticas antes de activarlas.

## Retirada y recuperación

Para retirar la integración limpiamente:

1. Desactiva o elimina automatizaciones que usen entidades ALLPOWERS.
2. Elimina la entrada de configuración ALLPOWERS BLE en Dispositivos y servicios.
3. Si instalaste mediante Marketplace, desinstala ALLPOWERS BLE desde
   Marketplace y reinicia Home Assistant.
4. Si instalaste manualmente, borra `custom_components/allpowers_ble` y reinicia.
5. Comprueba que no quedan entidades ni dispositivos huérfanos y limpia helpers si hace falta.

Si planeas reinstalar, guarda antes un diagnóstico saneado para comparar historial
de ruta y detección de modelo tras la recuperación.

## Contrato de comunicación y clase IoT

El manifiesto declara `iot_class: local_polling` porque la operación normal de
los perfiles de polling activo depende de solicitudes periódicas locales de
estado y, al mismo tiempo, consume notificaciones push. AP S700 V2.0 es una
excepción pasiva: usa notificaciones espontáneas FFF1 y no recibe escrituras de
solicitud de estado.

- Ruta de polling: los perfiles activos envían una solicitud de estado cada
  `status_interval` configurado; S700 V2.0 no la envía.
- Ruta push: las notificaciones de estado y ajustes pueden llegar en cualquier
   momento y actualizan entidades sin esperar a la siguiente solicitud.
- Ruta de recuperación: el tráfico de watchdog y reconexión solo recupera la
   salud del transporte, no acelera el polling normal.

La base de evidencia y justificación de esta clasificación está trazada en la
issue #55 y en la decisión de arquitectura 0003.

Cada operación periódica tiene disparador y límite inferior explícitos:

| Operación periódica | Disparador | Valor inicial | Límite inferior |
|---|---|---:|---:|
| Solicitud de estado | Sesión conectada y sin solicitud en el intervalo | 20 s | 10 s |
| Keepalive de ajustes (opcional) | Activado y sin keepalive en el intervalo (más un envío inicial tras ajustes frescos) | 540 s | 60 s |
| Reintento de reconexión con backoff | Fallo de conexión o desconexión | 1 s inicial, tope 60 s | Piso de jitter 0 s, mínimo configurable del tope 5 s |
| Reconexión por watchdog de telemetría | Sin telemetría fresca en la ventana watchdog | 45 s | Debe ser mayor que stale timeout |
| Reconexión por watchdog de transporte | Sin paquetes BLE en la ventana watchdog | 45 s | Debe ser mayor que stale timeout |

Intervalos agresivos pueden saturar el adaptador local o la capacidad de
conexión del Bluetooth Proxy, especialmente con varios dispositivos. Mantén los
valores por defecto salvo que tengas una razón medida para ajustarlos.

## Opciones

| Opción | Valor inicial | Restricción |
|---|---:|---|
| Intervalo de solicitud de estado | 20 s | 10–120 s |
| Caducidad de telemetría | 30 s | 15–300 s |
| Tiempo del watchdog de telemetría y transporte | 45 s | 25–600 s |
| Retardo máximo de reconexión | 60 s | 5–300 s |
| Caducidad de ajustes | 600 s | 60–3600 s |
| Confirmación de comandos de salida | 30 s | Interno, provisional; independiente de la frescura de estado |
| Confirmación de ajustes/keepalive | 60 s | Interno, provisional; independiente de la frescura de ajustes |
| Keepalive de ajustes | Desactivado | Oculto en perfiles `AP S*` de solo telemetría salvo que ya esté activado. En candidatos no identificados no envía escrituras de ajustes, pero puede solicitar estado o renovar la conexión. Consulta [Keepalive de ajustes](#keepalive-de-ajustes). |
| Intervalo de keepalive | 540 s | 60–540 s; debe ser menor que la caducidad de ajustes mientras esté activado. No se ofrece en perfiles `AP S*` de solo telemetría; su entidad numérica, desactivada por defecto, no tiene efecto. |
| Cargador de coche | Desactivado | Experimental; no se ofrece para modelos `AP S*` de solo telemetría |
| Control experimental de salida CA | Desactivado | Solo aparece con una [estación elegible](#controles-experimentales-de-ca-y-cc); exige aceptar los riesgos |
| Control experimental de salida CC | Desactivado | Mismas condiciones, independiente de CA |

El orden estricto es `status_interval < stale_timeout < watchdog_timeout`.
Cuando el keepalive de ajustes está activado,
`settings_keepalive_interval` debe ser menor que `settings_stale_timeout`. Cada
rango temporal se aplica también cuando el keepalive está desactivado.

Los cambios de opciones se aplican en caliente, incluso durante la inicialización,
sin reiniciar el cliente Bluetooth ni recargar la integración.

### Keepalive de ajustes

Hay tres tipos de tráfico que es fácil confundir:

| Tráfico | Qué envía | Cuándo |
|---|---|---|
| Consulta de estado | Una solicitud de estado; no cambia los ajustes | En cada intervalo de solicitud de estado, en estaciones que usan polling. La opción de keepalive no le afecta. |
| Keepalive automático de ajustes | Una escritura que repite los ajustes actuales de la estación | Solo con la opción activada: una vez al recibir ajustes recientes en cada conexión Bluetooth y después cuando pasa el intervalo sin ninguna escritura de ajustes |
| Botón **Enviar keepalive de ajustes** | La misma escritura, una sola vez | Solo al pulsarlo, aunque la opción automática esté desactivada. La entidad del botón está desactivada por defecto. |

Ambas escrituras de keepalive requieren un perfil compatible (R600 o VOLIX P1800,
hardware `0.3`) y ajustes recientes de la sesión Bluetooth actual. Se bloquean
mientras otro cambio de ajustes espera confirmación. La opción puede aparecer en
otras estaciones, como AP R1500 LITE o AP S700 V2.0, pero los perfiles sin ese soporte
nunca reciben escrituras de ajustes. Si el modelo o la autorización de escritura no
están confirmados, el mantenimiento automático puede solicitar estado. Si los ajustes
siguen faltando o no son seguros al llegar el intervalo configurado, puede renovar la
conexión Bluetooth. Esto también puede ocurrir en un candidato sin identificar; la
opción automática no controla solo escrituras de ajustes.

Si una escritura de keepalive en un R600 no va seguida de una notificación nueva de
ajustes, la integración renueva la sesión Bluetooth al siguiente intervalo de
keepalive. La nueva sesión debe aportar ajustes recientes antes de otra escritura.
En un perfil compatible, la escritura inicial de keepalive se realiza una vez tras
recibir ajustes recientes en cada conexión Bluetooth.

Plantéate la opción automática solo si los controles de ECO, modo de trabajo o tiempo
de apagado ECO dejan de estar disponibles porque los ajustes caducan. Puede ayudar a
mantener esos datos recientes, pero no está garantizado.

> **Antes de activarlo:** según el modelo, el firmware y las condiciones, la estación
> puede emitir pitidos, permanecer encendida o cambiar su apagado automático, y
> consumir más batería. Son efectos posibles, no confirmados en todas las estaciones.
> Activar el keepalive no garantiza evitar el apagado, y desactivarlo no garantiza
> silencio, reposo ni menor consumo.

Para activarlo o desactivarlo:

1. Abre **Ajustes → Dispositivos y servicios → ALLPOWERS BLE** y selecciona
   **Configurar** en tu estación.
2. Despliega **Temporización avanzada**.
3. Marca o desmarca **Activar keepalive de ajustes** y envía el formulario.

El cambio se aplica sin reiniciar. Al desactivarlo se detienen las escrituras
automáticas aún no enviadas; no se puede deshacer una ya enviada. Los avisos de
Repairs por pérdida de conexión funcionan igual con el keepalive activado o no.

## Reconfiguración de la entrada

Usa **Ajustes -> Dispositivos y servicios -> ALLPOWERS BLE -> Reconfigurar**
cuando necesites cambiar datos de configuracion de la entrada sin eliminarla.

Un arranque fallido cierra el cliente BLE antes de devolver el error a Core,
incluidos errores inesperados y cancelaciones. Se descargan las plataformas
parcialmente inicializadas y se elimina el runtime fallido antes del reintento.
Si falla esa limpieza parcial, se bloquean nuevos arranques de la entrada hasta
reiniciar Home Assistant; no basta con recargar la integracion.

- Campos reconfigurables: direccion Bluetooth y nombre visible.
- Cambiar la direccion requiere elegir expresamente la relacion fisica:
  - **Mismo dispositivo:** migra el registro conservando los IDs de entidades y
    dispositivo, nombres, areas y otras personalizaciones. Tras el primer cambio,
    una identidad opaca estable deja de depender de la direccion Bluetooth.
  - **Dispositivo de sustitucion:** elimina los registros de entidades y
    dispositivos de esta entrada y crea identidades nuevas. Las automatizaciones
    y los paneles no se transfieren automaticamente. Volver a una direccion
    anterior no restaura las personalizaciones ni los IDs predeterminados del
    dispositivo sustituido. Los nuevos IDs incluyen un prefijo persistente por
    generacion; los IDs migrados o personalizados no se renombran.
- Si una sustitucion falla antes de modificar los registros originales, volver
  a la direccion registrada original eligiendo **Mismo dispositivo** cancela la
  sustitucion pendiente sin perder registros ni referencias.
- Una transicion pendiente se recupera sin cambiar la direccion de destino:
  **Mismo dispositivo** reintenta la migracion; **Dispositivo de sustitucion**
  descarta los registros anteriores. El reintento reconoce registros ya migrados.
- El protocolo BLE no permite verificar la identidad fisica; debes confirmarla.
  Los registros solo cambian tras recibir telemetria valida durante el arranque,
  sin modificar otras entradas. Las colisiones se rechazan antes de iniciar la
  migracion. Un fallo inesperado durante la actualizacion conserva la transicion
  pendiente para reintentarla; migrar no elimina los registros originales.
- La reconfiguracion valida el candidato por GATT antes de aplicar cambios. Los
  perfiles activos solicitan estado; las estaciones pasivas conocidas esperan
  notificaciones push y conservan ese modo tras
  reiniciar Home Assistant y al reconfigurar la misma direccion.
- **Mismo dispositivo** traslada la pista pasiva a la nueva direccion;
  **Dispositivo de sustitucion** no la transfiere a la unidad nueva. La pista solo
  suprime solicitudes de estado y no establece la identidad del modelo ni permite
  escrituras.
- Si Core indica `FAILED_UNLOAD`, reinicia Home Assistant en vez de recargar.
  Se bloquea la reconfiguracion y las opciones guardadas quedan pendientes hasta
  el reinicio. Las escrituras de salida y de ajustes, incluido el keepalive, se
  detienen al comenzar la descarga; el sondeo de estado y la telemetría pueden
  continuar hasta reiniciar Home Assistant. Repairs y diagnosticos indican el
  requisito sin perder identidades.
  Durante `UNLOAD_IN_PROGRESS` tambien se bloquea la reconfiguracion y los cambios
  quedan pendientes. Se detectan los fallos de limpieza posteriores de Core; borrar
  la entrada elimina su Repair persistente de descarga.
  Consulta la [recuperacion](troubleshooting.md#integration-unload-failed).
- Los objetivos duplicados se rechazan para mantener una entrada por dispositivo.
- Si cancelas el flujo, la entrada no se modifica.
- Los cambios de configuracion provocan una sola recarga; si no hay cambios, no
  se recarga. Como excepcion, una entrada en `SETUP_RETRY` o `SETUP_ERROR` vuelve
  a intentar la inicializacion de inmediato. Una entrada descargada expresamente
  no se inicia si la reconfiguracion no cambia sus datos.
- La inicializacion comprueba los cambios recibidos mientras arranca el cliente.
  Si el cliente obsoleto agota el tiempo de espera, la nueva configuracion se
  inicia en el mismo intento, sin esperar al temporizador de Home Assistant.

Usa **Opciones** para el ajuste en runtime (`status_interval`, watchdog y
keepalive). No uses reconfiguracion para esos valores opcionales.

## Idiomas

Las traducciones distintas del inglés y el español son traducciones
comunitarias asistidas por máquina y pueden contener errores; los textos que
falten se muestran en inglés. Las correcciones de hablantes nativos son
bienvenidas: edita solo el archivo
`custom_components/allpowers_ble/translations/<idioma>.json` correspondiente y
abre una pull request (consulta
[Contribuir](../CONTRIBUTING.md#translations)).

## Diagnósticos

Los diagnósticos incluyen contadores de conexión, paquetes válidos, descartes del
parser, errores de protocolo, errores de escritura y watchdog (total, telemetría
y transporte), además de las últimas marcas temporales, estado en caché,
clasificación del modelo y opciones.
Los identificadores Bluetooth se redactan de forma recursiva en campos
estructurados y cadenas anidadas. Los nombres del dispositivo y el título de la
entrada se sustituyen por un marcador de redacción en los diagnósticos. El
campo `last_error` conserva la categoría del error con detalle saneado y se
publica en los diagnósticos. No se almacenan credenciales de nube.

Para activar registros de depuración de forma temporal:

```yaml
logger:
  logs:
    custom_components.allpowers_ble: debug
    bleak_retry_connector: debug
```

Consulta [Resolución de problemas](troubleshooting.md).

## Repairs de Home Assistant

La integración crea Repairs solo para condiciones persistentes y accionables,
y los cierra automáticamente cuando se recuperan:

- `persistent_no_route` tras fallos repetidos sin ruta conectable.
- `repeated_watchdog_resets` tras reconexiones repetidas por watchdog.
- `invalid_migrated_options` cuando no se pueden migrar con seguridad opciones legacy.

Las reconexiones transitorias no crean Repairs.


## Más documentación

- [Matriz de compatibilidad](compatibility.md) y [guía de cualificación HIL](hil-qualification.md).
- [Resolución de problemas](troubleshooting.md).
- [Protocolo](protocol.md) y [arquitectura](architecture/README.md).
- [Flujo de desarrollo](development.md), [estrategia de calidad](quality.md) y [hoja de ruta](roadmap.md).
- [Contribuir](../CONTRIBUTING.md), [política de seguridad](../SECURITY.md) y [licencia MIT](../LICENSE).
