# Octopus Spain para Home Assistant

Integración personalizada de Home Assistant para clientes de [Octopus Energy España](https://octopusenergy.es/).
Lee de tu cuenta el crédito Octopus, la última factura de electricidad y de gas, el saldo del Solar Wallet y el
consumo eléctrico por horas.
También importa ese consumo en las estadísticas de Home Assistant, para que puedas usarlo en el panel de Energía.

Es una bifurcación (fork) de [ha-octopus-spain](https://github.com/MiguelAngelLV/ha-octopus-spain), de
Miguel Ángel López Vicente. Gracias a su autor por el trabajo original. Esta versión habla con Octopus a través de la
biblioteca cliente [`octopus-kraken`](https://pypi.org/project/octopus-kraken/), que en Python se importa como `octopy`.

Los datos no son en tiempo real. La integración consulta a Octopus cada dos horas, y el consumo que recibe suele ser
de uno o varios días atrás.

## Requisitos

- Home Assistant 2025.11.0 o posterior.
- Una cuenta de cliente de Octopus Energy España.
- Para instalarla desde el Marketplace, Home Assistant 2026.11 o posterior y una cuenta de GitHub. En versiones
  anteriores, [HACS](https://hacs.xyz/). También se puede instalar a mano, sin ninguno de los dos.

## Instalación

### Con el Marketplace (Home Assistant 2026.11 o posterior)

Desde la versión 2026.11, Home Assistant incluye HACS con el nombre de
[Marketplace](https://www.home-assistant.io/integrations/marketplace/). Este botón abre este repositorio en el
Marketplace de tu Home Assistant:

[![Abre este repositorio en el Marketplace de tu Home Assistant.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=kallewesterling&repository=ha-octopus-spain&category=integration)

También puedes hacerlo a mano:

1. Ve a _Ajustes > Marketplace_ y elige la opción de añadir desde un enlace (en inglés, _Add from link_).
2. Pega la URL `https://github.com/kallewesterling/ha-octopus-spain` y añádela. Si aún no has conectado tu cuenta de
   GitHub, el Marketplace te lo pide: la necesita para los repositorios que no están en su catálogo.
3. Abre «Octopus Spain (octopy)» en la lista e instálala. El nombre lleva «(octopy)» para distinguirla de la
   integración original, que se llama «Octopus Spain».

Si ya la tenías instalada con HACS, no hace falta que la instales otra vez: Home Assistant la pasa al Marketplace al
actualizarse a la versión 2026.11.

Las versiones nuevas aparecen en _Ajustes > Actualizaciones_. Pueden tardar hasta 48 horas, porque es cada cuánto
consulta el Marketplace los repositorios añadidos desde un enlace. Después de actualizar, reinicia Home Assistant.

### Con HACS (Home Assistant 2026.10 o anterior)

HACS no se puede instalar en Home Assistant 2026.11 o posterior.

1. En HACS, abre el menú de los tres puntos y entra en los repositorios personalizados.
2. Pega la URL `https://github.com/kallewesterling/ha-octopus-spain`, elige el tipo _Integración_ y añádelo.
3. Busca «Octopus Spain (octopy)» en HACS y descárgala.
4. Reinicia Home Assistant.

### Manual

1. Descarga este repositorio.
2. Copia la carpeta `custom_components/octopus_spain` dentro de la carpeta `custom_components` de tu configuración
   de Home Assistant. Si esa carpeta no existe, créala.
3. Reinicia Home Assistant.

## Configuración

1. Ve a _Ajustes > Dispositivos y servicios > Añadir integración_ y busca «Octopus Spain».
2. En «Iniciar sesión con», elige una de las dos formas de iniciar sesión:
   - «Correo electrónico y contraseña»: los de tu cuenta de Octopus Energy.
   - «Clave API»: una clave API de tu cuenta de Octopus Energy.
3. Escribe los datos que te pide el siguiente paso.

La integración inicia sesión con esos datos antes de guardarlos. Si Octopus no los acepta, el asistente te lo dice
y puedes corregirlos. Si no ha podido conectar con Octopus, puede que tus datos sean correctos: inténtalo de nuevo
unos minutos después.

Un inicio de sesión puede dar acceso a más de una cuenta de Octopus. Todas quedan en la misma entrada de la
integración. La misma cuenta no se puede añadir dos veces: si lo intentas, el asistente termina con el
mensaje «Esta cuenta ya está configurada.»

### Cambiar el inicio de sesión

Para cambiar de forma de iniciar sesión, o para guardar datos nuevos (por ejemplo, después de cambiar la contraseña),
usa la opción de reconfigurar de la entrada, en la página de la integración. Te vuelve a preguntar la forma de iniciar
sesión y los datos. Los datos nuevos tienen que ser de la misma cuenta. Para añadir otra cuenta distinta, añade la
integración otra vez.

### Si Octopus rechaza los datos guardados

Si Octopus deja de aceptar los datos guardados, Home Assistant deja de actualizar la cuenta y te pide volver a iniciar
sesión. Escribe de nuevo la clave API, o el correo electrónico y la contraseña, según la forma que tuvieras
configurada.

## Entidades

Cada cuenta de Octopus aparece como un dispositivo llamado «Octopus Energy» seguido del número de cuenta, por ejemplo
«Octopus Energy A-12345678». Los nombres de sus sensores se muestran en español o en inglés, según el idioma de
Home Assistant.

Todas las cuentas tienen estos tres sensores:

| Sensor | Unidad | Qué indica |
| --- | --- | --- |
| Crédito Octopus | € | Saldo de electricidad de la cuenta en Octopus. |
| Última factura | € | Importe de la última factura de electricidad. Lee la nota de más abajo. |
| Último consumo horario | kWh | Consumo de una sola hora: la más reciente de la que Octopus ha dado datos. |

Estos otros solo se crean si la cuenta tiene lo que muestran:

| Sensor | Unidad | Solo si la cuenta tiene | Qué indica |
| --- | --- | --- | --- |
| Solar Wallet | € | Solar Wallet | Saldo del Solar Wallet de la cuenta. |
| Crédito de gas | € | gas | Saldo de gas de la cuenta en Octopus. |
| Última factura de gas | € | gas | Importe de la última factura de gas. Tiene los mismos atributos que «Última factura». |

Si la cuenta pasa a tener gas o Solar Wallet, sus sensores se crean solos en la siguiente actualización. Si deja de
tenerlos, la integración borra esos sensores. Hasta la versión 0.5.1 todas las cuentas tenían un sensor Solar Wallet,
que valía 0 si la cuenta no tenía Solar Wallet: al actualizar, ese sensor se borra en las cuentas que no lo tienen.

Todos los sensores se actualizan a la vez: al cargar la integración y, después, cada dos horas.

Si tu inicio de sesión pasa a tener acceso a una cuenta nueva, sus sensores se crean solos en la siguiente
actualización.

### Última factura

El estado es el importe total de la última factura de electricidad, con impuestos: lo que Octopus te ha facturado.

El sensor tiene tres atributos que son fechas, en horario de España:

- `Inicio`: primer día facturado.
- `Fin`: último día facturado. Hasta la versión 0.5.1 era el día siguiente.
- `Emitida`: fecha de emisión de la factura.

Y tres con los totales de la factura, en euros:

- `Importe neto`: total antes de impuestos.
- `Impuestos`: total de impuestos.
- `Importe bruto`: total con impuestos. Es el mismo valor que el estado del sensor.

Hasta la versión 0.4.0 el sensor leía un tipo de documento que las cuentas españolas no usan, y se quedaba en
desconocido (`unknown`). Las facturas de gas tienen su propio sensor, «Última factura de gas».

Si la cuenta aún no tiene ninguna factura, el estado del sensor es desconocido (`unknown`) y los atributos no
tienen valor.

### Último consumo horario

Este sensor no es un contador ni una medida en tiempo real. Es una sola lectura: el consumo de la hora más reciente
entre las que Octopus ha devuelto para los últimos siete días (días en UTC, hoy incluido). Esa lectura suele tener
varios días de antigüedad, porque los datos del contador llegan con retraso; el atributo `start_time` dice de cuándo
es.

Sus atributos son:

- `start_time` y `end_time`: la hora a la que corresponde la lectura.
- `unit`: la unidad que indica Octopus.
- `measurement_count`: cuántas lecturas ha devuelto Octopus para esos siete días.

Si Octopus no ha devuelto ninguna lectura para esos siete días, el estado es desconocido (`unknown`).

Para ver el consumo hora a hora, usa la estadística que se explica en
[Consumo en el panel de Energía](#consumo-en-el-panel-de-energía).

### Identificadores de las entidades

- En una instalación nueva, Home Assistant forma el identificador con el nombre del dispositivo y el del sensor, así
  que incluye el número de cuenta. Con Home Assistant en español será, por ejemplo,
  `sensor.octopus_energy_a_12345678_ultima_factura`. Con Home Assistant en inglés,
  `sensor.octopus_energy_a_12345678_last_invoice`.
- Las instalaciones anteriores a la agrupación por dispositivo conservan los identificadores que ya tenían, por
  ejemplo `sensor.solar_wallet`, `sensor.octopus_credit`, `sensor.ultima_factura_octopus` y
  `sensor.consumo_por_hora`.

Puedes ver los identificadores reales en la página del dispositivo.

## Consumo en el panel de Energía

La integración importa el consumo por horas como una estadística de largo plazo de Home Assistant. No es una entidad:
no la verás entre los sensores del dispositivo. Para guardarla hace falta la integración Recorder de Home Assistant.

- Identificador: `octopus_spain:energy_consumption_<cuenta>`, con el número de cuenta en minúsculas y un guion bajo
  en lugar del guion.
  Para la cuenta `A-12345678` es `octopus_spain:energy_consumption_a_12345678`.
- Nombre: «Consumo Electrico». Si tu inicio de sesión tiene varias cuentas, lleva el número de cuenta detrás:
  «Consumo Electrico (A-12345678)».
- Unidad: kWh.

Cómo se rellena:

- La primera vez se importa desde el día 1 del mes en curso (medianoche en horario de España). Los meses anteriores no
  se importan.
- Después se añaden las horas nuevas tras cada actualización, es decir, cada dos horas.
- Al cargar la integración y, después, una vez al día, se repasan los 10 días anteriores a la última hora guardada.
  Así se recogen las horas que Octopus publica tarde o corrige dentro de ese plazo.
- Si falla la petición de un día, la importación se detiene en ese día y lo reintenta tras la siguiente
  actualización.

Para añadirla al panel de Energía:

1. Abre la configuración del panel de Energía.
2. En el apartado de la red eléctrica, añade un consumo.
3. Elige la estadística «Consumo Electrico».

Como Octopus da el consumo con retraso, lo normal es que el panel muestre el consumo de días pasados y no el de hoy.

## Ejemplos de uso

Los identificadores de estos ejemplos son de muestra. Cámbialos por los de tus entidades (mira
[Identificadores de las entidades](#identificadores-de-las-entidades)).

### Tarjeta

Una tarjeta de entidades con los saldos, la última factura y sus fechas:

```yaml
type: entities
title: Octopus Spain
entities:
  - entity: sensor.octopus_energy_a_12345678_ultima_factura
    name: Última factura
  - entity: sensor.octopus_energy_a_12345678_solar_wallet
    name: Solar Wallet
  - entity: sensor.octopus_energy_a_12345678_credito_octopus
    name: Crédito Octopus
  - type: attribute
    entity: sensor.octopus_energy_a_12345678_ultima_factura
    name: Inicio
    icon: mdi:calendar-start
    attribute: Inicio
  - type: attribute
    entity: sensor.octopus_energy_a_12345678_ultima_factura
    name: Fin
    icon: mdi:calendar-end
    attribute: Fin
  - type: attribute
    entity: sensor.octopus_energy_a_12345678_ultima_factura
    name: Emitida
    icon: mdi:email-fast-outline
    attribute: Emitida
```

### Aviso cuando hay una factura nueva

Esta automatización crea una notificación cuando cambia el atributo `Emitida` de la última factura.

Los sensores pasan a no disponible (`unavailable`) cuando falla una actualización, y entonces el atributo desaparece
hasta que vuelven. La condición evita que eso cuente como una factura nueva: solo deja pasar el cambio si el sensor
tenía un valor antes y lo tiene después.

```yaml
alias: Aviso de nueva factura de Octopus
triggers:
  - trigger: state
    entity_id: sensor.octopus_energy_a_12345678_ultima_factura
    attribute: Emitida
conditions:
  - condition: template
    value_template: >-
      {% set sin_valor = ['unavailable', 'unknown'] %}
      {{ trigger.from_state is not none
         and trigger.from_state.state not in sin_valor
         and trigger.to_state is not none
         and trigger.to_state.state not in sin_valor
         and trigger.to_state.attributes.get('Emitida') is not none }}
actions:
  - action: persistent_notification.create
    data:
      title: Nueva factura de Octopus
      message: >-
        Importe: {{ trigger.to_state.state }} €.
        Periodo: del {{ trigger.to_state.attributes.get('Inicio') }}
        al {{ trigger.to_state.attributes.get('Fin') }}.
```

Con esta condición, una factura que llegue justo cuando el sensor vuelve de estar no disponible no genera aviso.

## Solución de problemas

### Registro de depuración

Añade esto a `configuration.yaml` y reinicia Home Assistant:

```yaml
logger:
  default: warning
  logs:
    custom_components.octopus_spain: debug
    octopy: debug
```

Si ya tienes una sección `logger:`, añade solo las dos líneas de `logs:`. La primera es el registro de la integración
y la segunda, el de la biblioteca cliente.

El registro de depuración incluye tu número de cuenta. Revísalo antes de compartirlo.

### Sensores no disponibles

Un sensor está no disponible (`unavailable`) cuando la última actualización ha fallado: no se ha podido iniciar
sesión o conectar con Octopus, no se ha podido obtener la lista de cuentas o no se han podido leer los datos de
ninguna cuenta. También lo está si tu inicio de sesión ya no tiene acceso a esa cuenta. No hace falta hacer nada:
Home Assistant lo vuelve a intentar en la siguiente actualización y el sensor recupera su valor cuando funciona.

Si tienes varias cuentas y solo falla la lectura de una, esa cuenta conserva sus últimos valores y no pasa a no
disponible.

Si Octopus ha rechazado tus datos, la integración no lo reintenta sola. Home Assistant te pide volver a iniciar sesión
(mira [Si Octopus rechaza los datos guardados](#si-octopus-rechaza-los-datos-guardados)).

Un estado desconocido (`unknown`) es otra cosa: la actualización ha funcionado, pero no hay valor para ese sensor.

Si con una versión anterior añadiste la misma cuenta dos veces, la integración lo avisa en el registro de Home
Assistant. Borra una de las dos entradas.

### Avisar de un problema

Abre una incidencia en <https://github.com/kallewesterling/ha-octopus-spain/issues>. Esta bifurcación tiene su propio
código, así que no uses el repositorio original para problemas de esta versión.

## Desarrollo

Las pruebas sin conexión y el linter son los mismos que ejecuta la integración continua
(`.github/workflows/test.yml`, con Python 3.14). La instalación de las pruebas incluye Home Assistant.

```sh
python -m pip install -r requirements-test.txt -r requirements-test-ha.txt
python -m pytest -m "not live"
```

```sh
python -m pip install -r requirements-lint.txt
ruff check .
ruff format --check .
```

Las pruebas marcadas como `live` llaman a la API real de Octopus y se omiten si no hay credenciales. Para ejecutarlas,
copia `.env.test.example` a `.env.test`, rellénalo y ejecuta `python -m pytest -m live` en un entorno sin
`requirements-test-ha.txt`, porque ese plugin bloquea las conexiones de red.

## Licencia

Este proyecto se distribuye bajo la licencia MIT. Consulta el archivo [LICENSE](LICENSE).
