# Blackboard para tu IA

Pregúntale a tu IA por tu Blackboard como se lo preguntarías a un compañero:

- «¿Qué tengo que entregar esta semana?»
- «¿Se me ha pasado alguna entrega?»
- «¿Qué ha dicho la profesora de Historia en los anuncios?»
- «¿Qué nota tengo en Estadística y qué me comentó el profesor?»
- «Resúmeme las diapositivas del tema 3 de Química.»

Y si eres profesor: «¿Cuántas entregas me quedan por corregir?» o «¿Qué tengo que revisar antes de abrir el curso?»

Funciona con **Claude** (app de escritorio y Claude Code), **Codex** de OpenAI (app, CLI y extensión),
**Gemini CLI**, **GitHub Copilot** (VS Code y Copilot CLI), **Cursor**, **Windsurf** y **LM Studio**. En las
versiones web y de móvil de las IAs no funciona, porque el conector se ejecuta en tu ordenador.

Sirve para **cualquier universidad que use Blackboard Learn** (Ultra u Original). Si tu campus virtual
es Moodle, Canvas u otro, no sirve.

**Si eres alumno**, tu IA puede leer tus cursos y, cuando tú se lo pides, entregar tareas y escribir en los
foros. **Si eres profesor**, también puede crear tareas, publicar anuncios, subir archivos y editar o borrar
lo publicado. El conector **no pone notas** ni descarga vídeos o grabaciones de clase.

---

## Instalarlo (un comando, unos 2 minutos)

Instala antes la IA que vayas a usar. Después:

**En Windows:** abre **PowerShell** (pulsa la tecla Windows, escribe `PowerShell` y pulsa Intro), pega esta línea y
pulsa Intro:

```powershell
irm https://raw.githubusercontent.com/eldemee/blackboard-learn-mcp/main/instalar.ps1 | iex
```

**En Mac:** abre la app **Terminal**, pega esta línea y pulsa Intro:

```sh
curl -LsSf https://raw.githubusercontent.com/eldemee/blackboard-learn-mcp/main/instalar.sh | sh
```

El instalador lo hace todo solo:

1. Si no lo tienes, instala [uv](https://docs.astral.sh/uv/), la herramienta que se encarga de Python.
2. Instala el conector.
3. Te enseña las IAs que ha encontrado en tu ordenador y te pregunta en cuáles lo instala (Intro = en todas).
   Antes de cambiar sus ajustes, guarda una copia (`.antes-blackboard-mcp.bak`), y no toca otros conectores.
4. Te pide **la dirección de tu Blackboard**: entra en el campus virtual de tu universidad con el navegador,
   copia la dirección que aparece arriba y pégala. Por ejemplo, `ev.us.es` en la Universidad de Sevilla.
5. Te ofrece iniciar sesión: se abre una ventana del navegador con la página de tu universidad y entras con tu
   usuario y contraseña de siempre.

Al terminar, **cierra y vuelve a abrir tu IA** para que cargue el conector.

### Solo Claude Desktop, sin usar la terminal

1. **Descarga** el archivo `blackboard.mcpb` de la página [Releases](../../releases/latest).
2. En la app de Claude, pulsa `Ctrl + ,` (en Mac, `Cmd + ,`) y entra en **Desktop app → Extensions**.
   **Arrastra** ahí el archivo. (Otra forma: **Advanced settings → Install extension** y eliges el archivo.)
3. Pulsa **Install**. Claude avisará de que la extensión tendrá acceso a tu ordenador y de que no está
   verificada, como pasa con cualquier extensión que no sea oficial. La primera vez tarda un par de minutos.
4. Pega **la dirección de tu Blackboard**, por ejemplo `ev.us.es`.

## Usarlo

Abre un chat nuevo y pregunta, por ejemplo, **«¿Qué tareas tengo en Blackboard?»**

- Si no le has dado la dirección de tu Blackboard, la IA te la preguntará. También puedes decírsela tú: «mi
  Blackboard es ev.us.es».
- **Cuando haga falta entrar**, se abre una ventana del navegador con la página de tu universidad. Si no la ves,
  mira en la barra de tareas. Entra con tu usuario y contraseña de siempre; la ventana se cierra sola. Después
  escribe a la IA **«listo»**.
- La IA puede pedirte permiso para usar cada herramienta: pulsa **Permitir** (o **Permitir siempre**).
- **La sesión caduca** tras unas horas sin usarla. Cuando pase, se abre otra vez la ventana para que vuelvas a
  entrar.
- **Cambiar de universidad:** dile a la IA «mi Blackboard ahora es …». En la extensión de Claude Desktop, la
  dirección se cambia en `Ctrl + ,` → Desktop app → Extensions → Blackboard.

### Para alumnos

| Pídele… | Herramienta |
|---|---|
| Entregas y fechas, con su estado: sin entregar, entregada o corregida | `ver_tareas` |
| Entregar una tarea con texto, un archivo o ambos y añadir un comentario | `entregar_tarea` |
| Ver los foros de debate y leer los 100 mensajes y respuestas más recientes de un foro | `ver_foros`, `leer_foro` |
| Publicar un mensaje en un foro o responder a otro mensaje | `responder_foro` |
| Anuncios de los profesores, con los adjuntos | `ver_anuncios` |
| Tus notas, con los comentarios del profesor | `ver_notas` |
| Qué hay en un curso: carpetas, actividades y archivos | `ver_contenido_curso` |
| Las instrucciones de una tarea | `ver_enunciados` |
| Leer un PDF, un PowerPoint `.pptx` (con las notas del orador) o un Word `.docx` | `leer_archivo` |
| Un resumen de cómo vas | `resumen` |
| Tus cursos, los profesores con su email y tu perfil | `listar_cursos`, `ver_profesores`, `mi_perfil` |
| Descargar apuntes y diapositivas a tu carpeta de Descargas (sin vídeos) | `descargar_archivo`, `descargar_materiales_curso` |
| Guardar o cambiar la dirección de tu Blackboard | `configurar_blackboard` |
| Entrar con otra cuenta o cerrar la sesión | `iniciar_sesion`, `cerrar_sesion` |

**Una entrega no se puede retirar.** Indica el título exacto de la tarea. Si hay varias con ese título,
la IA te enseñará los ID de sus columnas para que elijas. El archivo debe estar en tu carpeta de usuario
y ocupar como máximo 100 MB. Blackboard admite entregas de texto en Ultra y Original, pero solo documenta
los adjuntos de alumnos para Original. Si falla la entrega después de crear el intento, comprueba en
Blackboard si quedó como borrador antes de repetirla.

Los foros están disponibles para alumnos y profesores en cursos **Ultra**. Prueba con «Lee el foro de
dudas de Química» o «Responde al mensaje de Ana con este texto…».

### Para profesores (en pruebas)

Estas herramientas se activan solas en los cursos donde eres profesor. Si también eres alumno, puedes
preguntarle a tu IA qué rol tienes en cada curso.
Puedes publicar anuncios, archivos y tareas al momento o programarlos para una fecha y hora según el
reloj de tu ordenador.

| Pídele… | Herramienta |
|---|---|
| Cuántos intentos te quedan por corregir, por actividad y en total | `profesor_pendientes_de_corregir` |
| Qué revisar antes de abrir el curso (fechas, puntos, contenido oculto y rúbricas) | `profesor_revisar_curso` |
| Cuántas notas hay, la media, la mediana, la mínima, la máxima y cuántas figuran como pendientes | `profesor_resumen_notas` |
| Las rúbricas del curso, con sus criterios, niveles y puntos | `profesor_rubricas` |
| Publicar un anuncio ahora o programarlo, con fecha de fin opcional | `profesor_crear_anuncio` |
| Subir un archivo al curso o a una carpeta y elegir desde cuándo se verá | `profesor_subir_archivo` |
| Crear una tarea con instrucciones, fecha de entrega, puntos, intentos y un archivo opcional | `profesor_crear_tarea` |
| Cambiar el título, el texto o la fecha de publicación de un anuncio, archivo, carpeta o tarea | `profesor_editar` |
| Borrar un anuncio, archivo, carpeta o tarea. **No se puede deshacer** | `profesor_borrar` |

En Blackboard Original, elige una carpeta del curso para subir el archivo o crear la tarea. En Ultra también
puedes usar la raíz. El archivo debe estar en tu carpeta de usuario y ocupar como máximo 100 MB.

Para editar o borrar, la IA puede consultar los ID en `ver_anuncios` y `ver_contenido_curso`.
Si quieres cambiar la fecha de entrega de una tarea ya creada, hazlo en Blackboard. Su API de contenidos
no permite cambiarla.

**Antes de usarlas, consulta la normativa de protección de datos de tu universidad.** Las herramientas
de revisión del curso no muestran nombres ni notas individuales y no leen el contenido de las entregas.
Los mensajes de los foros incluyen el autor si Blackboard lo facilita. Solo verás estadísticas cuando haya
**5 o más notas** en esa columna.

La [Ley de IA de la UE](https://ai-act-service-desk.ec.europa.eu/en/ai-act/annex-3) considera de alto riesgo,
con [algunas excepciones](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-6), los sistemas de IA
que evalúan el aprendizaje de los estudiantes.

Aún no hemos probado estas herramientas con una cuenta real de profesor. Si las pruebas, cuéntanos cómo
te ha ido en [Issues](../../issues), sin incluir datos de tus alumnos.

## Si algo falla

- **La IA no ve el conector:** ciérrala del todo y vuelve a abrirla. Si sigue sin verlo, vuelve a ejecutar el
  comando de instalación: al final dice en qué IAs lo ha añadido.
- **Al actualizar dice que no se ha podido instalar:** cierra tus IAs (Claude, Codex, VS Code...) y vuelve a
  ejecutar el comando.
- **«Falta la dirección de Blackboard»:** dile a la IA la dirección de tu campus virtual, por ejemplo «mi
  Blackboard es ev.us.es».
- **«No parece un Blackboard»** o **«No se puede conectar»:** revisa la dirección y tu conexión a internet.
- **No ves la ventana para entrar:** mira en la barra de tareas o detrás de la ventana de tu IA.
- **Cerrar la sesión o empezar de cero:** dile a la IA «cierra la sesión de Blackboard». También puedes borrar
  la carpeta `.blackboard-mcp` de tu carpeta de usuario (en Windows, `C:\Users\TuNombre\.blackboard-mcp`; en Mac
  está oculta: en Finder, pulsa `Cmd + Mayús + .` para verla).
- **Un enlace no se abre:** solo lee y descarga archivos de tu Blackboard. Los enlaces a otras webs (YouTube,
  artículos...) ábrelos en el navegador.
- **Un PowerPoint o un Word antiguo (`.ppt`, `.doc`) no se lee:** ábrelo y guárdalo como `.pptx` o `.docx`, o pásalo
  a PDF.
- **Otro error:** abre una incidencia en [Issues](../../issues) con el mensaje que te ha dado. Quita antes tus
  datos personales.

## Privacidad y uso responsable

- **Tu contraseña la escribes tú** en la web de tu universidad. El conector no la ve ni la guarda.
- **La sesión se guarda solo en tu ordenador**, en la carpeta `.blackboard-mcp`, y solo se envía a tu Blackboard
  (siempre cifrada, por https), nunca a otras webs. En esa carpeta también quedan el navegador que recuerda tu inicio
  de sesión y una copia de los archivos que la IA ha leído. Para borrarlo todo, pídele a la IA que cierre la sesión.
- **Solo toca tu Blackboard:** no lee ni descarga nada de otras webs, no descarga programas y solo guarda archivos
  dentro de tu carpeta de usuario.
- Lo que preguntas y lo que el conector lee de Blackboard pasa por la IA que uses, como el resto de tus conversaciones.
- **Los materiales son de sus autores.** Lo que leas o descargues es para tu uso personal. No lo compartas sin su
  permiso. Por eso tampoco descarga vídeos ni grabaciones de clase.
- Usarlo no te exime de cumplir las normas de tu universidad. Si tienes dudas, pregunta al servicio de
  informática de tu universidad.
- Es un proyecto independiente: **no tiene relación con Blackboard, Anthology ni ninguna universidad.**
  Blackboard es una marca de su titular.

Probado con Windows en la Universidad de Sevilla. Con otras universidades y en Mac debería funcionar igual,
pero aún no se ha probado: si lo usas, cuéntalo en [Issues](../../issues).

---

## Otras IAs o configuración a mano (avanzado)

El instalador deja el programa `blackboard-learn-mcp` en la carpeta que indica `uv tool dir --bin` (normalmente
`~/.local/bin`). Cualquier IA que admita servidores MCP locales (stdio) puede usarlo: el comando es la ruta
completa de `blackboard-learn-mcp` (en Windows, `blackboard-learn-mcp.exe`), sin argumentos. Por ejemplo, en
Claude Code:

```bash
claude mcp add --scope user blackboard -- ~/.local/bin/blackboard-learn-mcp
```

- La dirección de Blackboard se guarda en `~/.blackboard-mcp/config.json` y la comparten todas las IAs. La
  variable `BLACKBOARD_URL`, si la pones en la configuración de una IA, tiene prioridad.
- La sesión también se comparte: si entras desde una IA, las demás ya la tienen.
- `blackboard-learn-mcp entrar` abre la ventana para iniciar sesión; `blackboard-learn-mcp desinstalar` quita el
  conector de todas las IAs, y `uv tool uninstall blackboard-learn-mcp` borra el programa.
- Para actualizarlo, vuelve a ejecutar el comando de instalación.

### Desarrollo

```bash
uv run python -m unittest discover -s tests    # pruebas
uv build --wheel                               # el paquete que instala el comando
npx @anthropic-ai/mcpb pack . blackboard.mcpb  # la extensión de Claude Desktop
```

El código está en `src/blackboard_mcp/`. `server.py` define las herramientas, `blackboard_client.py` habla con
la API de Blackboard con la sesión del navegador, `login.py` abre la ventana para iniciar sesión e
`instalador.py` añade el conector a cada IA.

---

## English

Ask your AI about your Blackboard Learn courses: deadlines, announcements, grades, course content, and the text
of PDF, PowerPoint and Word files. It works with any university that uses Blackboard Learn, and with Claude
(desktop and Claude Code), OpenAI Codex, Gemini CLI, GitHub Copilot (VS Code and CLI), Cursor, Windsurf and
LM Studio. On request, students can also submit assignments. Blackboard documents student file attachments
only for Original courses. Students and teachers can read and post in Ultra discussions.
The connector does not assign grades or download videos or class recordings.
Teachers can check work left to grade, review a course, see statistics for at least 5 grades and view rubrics
without seeing student names or individual grades in those reports. Teachers can also publish or schedule
announcements, files and assignments, and edit or delete course content and announcements.

**Install:** on Windows, run `irm https://raw.githubusercontent.com/eldemee/blackboard-learn-mcp/main/instalar.ps1 | iex`
in PowerShell; on Mac, run `curl -LsSf https://raw.githubusercontent.com/eldemee/blackboard-learn-mcp/main/instalar.sh | sh`
in Terminal. It installs uv if needed, adds the connector to every AI app it finds, and asks for your
Blackboard address (for example `learn.university.edu`). For Claude Desktop only, you can instead drag
`blackboard.mcpb` from [Releases](../../releases/latest) onto Settings → Desktop app → Extensions.

When you sign in, a browser window opens with your university's page; your password is never seen or stored.
The session is stored only on your computer and is sent only to your Blackboard. This is an independent project,
not affiliated with Blackboard, Anthology or any university.

## Licencia

[MIT](LICENSE)
