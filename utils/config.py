"""
Carga y valida la configuración del sistema desde config/config.yaml.

Usar SIEMPRE esta interfaz en vez de leer el YAML directamente en otros
módulos, para que la validación de esquema sea consistente en todo el
proyecto y los cambios de config no rompan silenciosamente algún módulo.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Antes de leer nada de os.environ (p.ej. IMAGE_GEN_API_KEY/AUDIO_GEN_API_KEY
# en los adaptadores multimodales, ver tool_integration/adapters/), asegura
# que .env ya se haya cargado al proceso — python-dotenv era dependencia
# declarada desde el inicio del proyecto pero nunca se llamaba a load_dotenv().
load_dotenv()


class LLMConfig(BaseModel):
    """
    Configuración del modelo de lenguaje que usa el agente para el
    trabajo real (distinto del modelo chico y siempre local del
    Conversation Engine, ver ConversationEngineConfig más abajo — no
    hay un único "cerebro" fijo, el modelo configurado acá puede ser
    local o en la nube según lo que el usuario elija). Por defecto un
    modelo local
    vía Ollama — nunca apunta a un servicio en la nube por defecto, hay
    que elegirlo explícitamente (`provider: openai_compatible`), para
    no romper el principio de "sin red inesperada" del resto del
    proyecto. kal se distribuye a usuarios con hardware muy distinto
    (ver docs/HISTORY.md, "Confirmación explícita: kal es para uso
    general, no personal") — alguien sin RAM/VRAM para un modelo local
    de 30B necesita poder apuntar a un proveedor en la nube (Qwen,
    Grok/xAI, OpenAI, OpenRouter, etc.) sin tocar código, solo config.
    """
    # "ollama": agent_core/llm/ollama_client.py (formato nativo /api/chat).
    # "openai_compatible": agent_core/llm/openai_compatible_client.py
    # (formato OpenAI, {base_url}/chat/completions) — sirve tanto para el
    # propio Ollama (F2, ya validado) como para cualquier proveedor real
    # que hable ese mismo formato: Qwen (DashScope, modo compatible),
    # Grok/xAI (api.x.ai/v1), OpenAI, OpenRouter, vLLM, etc. Requiere
    # LLM_API_KEY en el entorno (ver .env.example) — sin ella, kal falla
    # al arrancar con un error claro, nunca intenta sin autenticación.
    provider: Literal["ollama", "openai_compatible"] = "ollama"
    # Con provider: openai_compatible, tiene que ser la URL COMPLETA que
    # pide ese proveedor (incluido cualquier sufijo tipo "/v1" — p.ej.
    # "https://api.x.ai/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    # nunca se le agrega nada por detrás. El default de acá abajo es
    # correcto tal cual solo para provider: ollama.
    base_url: str = "http://localhost:11434"
    default_model: str = "qwen3-coder:30b"
    timeout_seconds: int = 120
    max_agent_steps: int = 8  # tope de iteraciones del loop de razonamiento/herramientas
    # Descomponer el objetivo en subtareas (agent_core/llm/planner.py) antes
    # de ejecutar, en vez de improvisar un paso ReAct a la vez. Overrideable
    # por request (ChatRequest.use_planner) sin tocar config.
    planning_enabled: bool = True
    # BUG REAL ENCONTRADO EN USO: con generación de imagen/audio/video corriendo
    # en la misma máquina (SDXL-turbo, etc.), Ollama puede quedar momentáneamente
    # sin responder (recargando el modelo en VRAM/RAM tras competir por el mismo
    # hardware) y una sola llamada de un paso intermedio del agente rompía TODA
    # la tarea con un ConnectionError, aunque Ollama estuviera bien un segundo
    # antes y un segundo después. Reintentar un par de veces con una pausa corta
    # antes de rendirse cubre ese hueco transitorio real (ver ollama_client.py).
    connection_retries: int = 2
    retry_backoff_seconds: float = 2.0
    # BUG REAL ENCONTRADO EN USO: pedido "genera una raqueta de tenis" —
    # el modelo generó la imagen correcta UNA vez y después, en el mismo
    # turno, generó 3 imágenes más de paisajes sin relación, sin llegar
    # nunca a una respuesta final (agotó max_agent_steps). El modelo
    # nunca ve el resultado visual (la observación es solo la ruta del
    # archivo) — no está "reintentando por mala calidad", pierde el
    # hilo. Una instrucción de prompt sola no alcanzó (confirmado: la
    # regla ya estaba activa cuando pasó esto). Tope estructural en el
    # código (ver agent_core/llm/agent_loop.py): más allá de esta
    # cantidad de llamadas a la MISMA herramienta en un mismo turno, se
    # rechaza sin ejecutar (cada llamada de generación real cuesta
    # minutos de cómputo en esta máquina, no es gratis dejarlo correr).
    max_tool_repeats: int = 3
    # BUG REAL ENCONTRADO EN USO (2026-07-27): agent_loop.py nunca fijaba
    # temperature en su llamada principal — heredaba el default alto de
    # Ollama (~0.8, pensado para charla creativa, no para decidir de forma
    # confiable si hay que llamar una herramienta). Mismo prompt exacto
    # ("lee este poema y entregame el audio", con audio_generation
    # disponible) probado dos veces seguidas: una vez el modelo respondió
    # con una negación falsa de capacidad en texto plano, sin ningún
    # intento de tool call; la otra, llamó a audio_generation
    # correctamente y generó el audio real. Mismo patrón que
    # ConversationEngineConfig.temperature (ver más abajo), aplicado acá
    # al loop principal de razonamiento/herramientas, no solo al
    # clasificador chico.
    temperature: float = 0.3
    # BUG REAL ENCONTRADO EN USO (2026-09-22): sin ningún tope de tokens
    # de salida, un pedido de transcribir el texto de una imagen subida
    # entró en un bucle de repetición y generó más de 14.000 tokens en
    # una sola respuesta sin llegar nunca a un stop token — 8+ minutos
    # de cómputo real en CPU sin ninguna señal al usuario, acotado solo
    # por timeout_seconds (600s) o por agotar la ventana de contexto
    # completa (32768 tokens en la config actual), lo que llegue primero.
    # Este tope (num_predict en Ollama, max_tokens en el formato OpenAI,
    # ver ollama_client.py/openai_compatible_client.py) no evita que el
    # modelo se repita, pero acota el peor caso a un tiempo finito y
    # razonable en vez de dejarlo correr hasta el límite de contexto.
    # 8192 es generoso a propósito: ya hay un caso real documentado
    # arriba (proyecto Android multi-archivo) que necesita respuestas
    # largas — bajarlo de más truncaría trabajo legítimo, no solo bucles.
    max_response_tokens: int = 8192
    # Recorte del toolset por capacidades (ver
    # agent_core/llm/agent_loop.py::_build_tools_from_registry y
    # agent_core/capability_broker.py): en la máquina de desarrollo
    # actual el prefijo real de cada llamada al agente medía 7.099
    # tokens, de los cuales ~6.000 eran los schemas de las 25
    # herramientas (85%), y su prefill en frío costaba 18,1s (medido con
    # qwen3.5:4b en iGPU, ver docs/HISTORY.md "overhead de tokens fijo").
    # Con esto encendido se exponen solo las herramientas de núcleo más
    # las que resuelven las capacidades que el Conversation Engine
    # detectó para ESTE turno — ~3.000 tokens, ~7,6s de prefill.
    #
    # Default False a propósito: la única señal de capacidades es el
    # Conversation Engine, que es fail-open (puede devolver None o
    # equivocarse, ver conversation_engine.py). Sin señal fiable no se
    # recorta nada — el comportamiento queda exactamente como siempre.
    tool_subset_by_capabilities: bool = False


class RuntimeSlotConfig(BaseModel):
    """
    Un `max_parallel` por Runtime real (ver agent_core/runtime/) —
    cuántas ejecuciones concurrentes tolera ANTES de que las
    siguientes esperen su turno (ver RuntimeManager.execute()). Nunca
    una cifra de memoria/VRAM: es una decisión de config que quien
    instala kal ajusta según SU hardware — 1 en una máquina sin VRAM
    dedicada (no puede tener 2 modelos grandes cargados a la vez, ver
    docs/HISTORY.md "Runtime Manager" 2026-07-25), mucho más alto para
    una API en la nube.
    """
    max_parallel: int = 1


class RuntimesConfig(BaseModel):
    ollama: RuntimeSlotConfig = RuntimeSlotConfig(max_parallel=1)
    openai_compatible: RuntimeSlotConfig = RuntimeSlotConfig(max_parallel=20)


class ShortTermConfig(BaseModel):
    max_tokens: int = 8000
    ttl_seconds: int | None = None


class MidTermConfig(BaseModel):
    backend: Literal["sqlite", "postgres"] = "sqlite"
    ttl_days: int = 30
    consolidation_interval_hours: int = 6


class PromotionConfig(BaseModel):
    min_repetitions: int = 3
    min_relevance_score: float = 0.75


class LongTermConfig(BaseModel):
    backend: Literal["chroma", "qdrant"] = "chroma"
    # embedded: chromadb corre embebido en el propio proceso, persistido
    # en disco local (data/long_term/chroma_persist). Sin red, sin
    # servicio aparte. http: usa el servicio `vector_store` de
    # docker-compose vía red interna — útil si varios procesos/workers
    # necesitan compartir el mismo índice.
    mode: Literal["embedded", "http"] = "embedded"
    persist_path: str = "data/long_term/chroma_persist"
    http_host: str = "vector_store"
    http_port: int = 8000
    # Modelo local de sentence-transformers. Se descarga una única vez
    # desde HuggingFace Hub la primera vez que se usa (requiere red esa
    # vez), luego queda cacheado en disco (~/.cache/huggingface) y no
    # vuelve a tocar la red. Sin llamadas a APIs externas por diseño.
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    promotion: PromotionConfig = PromotionConfig()


class MemoryConfig(BaseModel):
    short_term: ShortTermConfig = ShortTermConfig()
    mid_term: MidTermConfig = MidTermConfig()
    long_term: LongTermConfig = LongTermConfig()


class ErrorHandlingConfig(BaseModel):
    max_repair_attempts: int = 3
    strategies: dict[str, str] = Field(default_factory=dict)


class ImageGenConfig(BaseModel):
    backend: Literal["local", "api"] = "local"
    # SDXL-Turbo: mismo criterio de distilación que sd-turbo (1-4 pasos,
    # guidance_scale=0), pero arquitectura SDXL — mejor calidad y nativo a
    # 1024x1024 (a diferencia de sd-turbo/SD1.5, que degrada notablemente
    # fuera de 512x512). Sustancialmente más pesado: ~14GB de descarga
    # (fp32 — float16 no es fiable en CPU, mismo motivo que ya regía para
    # sd-turbo) y bastante más lento por imagen en CPU.
    model: str = "stabilityai/sdxl-turbo"
    # BUG REAL ENCONTRADO EN USO (2026-07-27): con 2 pasos, un pedido
    # simple ("un gato naranja durmiendo sobre un sofá azul") generó una
    # imagen que a primera vista parecía correcta, pero el gato tenía
    # una TERCERA oreja (deformidad sutil, fácil de pasar por alto). 4
    # es el máximo recomendado para SDXL-Turbo — mejora la precisión de
    # detalles finos (orejas/patas/etc.) sin costo de tiempo relevante
    # en CPU (sigue siendo "turbo", no el modelo completo de ~50 pasos).
    num_inference_steps: int = 4
    guidance_scale: float = 0.0
    height: int = 1024
    width: int = 1024
    artifact_dir: str = "data/artifacts/images"
    # backend="api": OpenAI Images. Requiere IMAGE_GEN_API_KEY en el entorno
    # (ver .env.example) — sin ella, la herramienta devuelve un error claro,
    # nunca cae silenciosamente al backend local.
    api_model: str = "dall-e-3"
    api_size: str = "1024x1024"


class AudioGenConfig(BaseModel):
    backend: Literal["local", "api"] = "local"
    voice_model: str = "es_ES-davefx-medium"
    artifact_dir: str = "data/artifacts/audio"
    # backend="api": OpenAI TTS. Requiere AUDIO_GEN_API_KEY en el entorno.
    api_model: str = "tts-1-hd"
    api_voice: str = "alloy"


class VideoGenConfig(BaseModel):
    fps: int = 24
    seconds_per_scene: int = 4
    artifact_dir: str = "data/artifacts/video"
    # VULNERABILIDAD REAL ENCONTRADA EN AUDITORÍA EXTERNA (Likay-OS,
    # 2026-09-26), B-3: `scenes` no tenía ningún tope — cada escena
    # dispara una generación de imagen (SDXL-Turbo) Y una narración TTS
    # reales, más su propio tramo de video. Un pedido (o una inyección
    # de prompt) con cientos de escenas es cómputo real sin control,
    # nunca un simple "pedido grande legítimo": un video explicativo
    # real rara vez pasa de una docena de escenas.
    max_scenes: int = 20


class STTConfig(BaseModel):
    backend: Literal["local"] = "local"
    # BUG REAL ENCONTRADO EN USO (2026-09-22): con "tiny" (~75MB, el
    # default anterior), el micrófono en vivo (ver agent_core/routers/
    # chat.py::transcribe_audio) no reconocía nada dicho por el usuario
    # con ruido ambiental real de fondo. Evaluado en vivo, no a ciegas:
    # mismo audio real con ruido sintético mezclado (voz + pink noise),
    # comparado tiny/base/small — "tiny" y "base" perdieron la primera
    # palabra ("Hola") por igual, SOLO "small" la recuperó
    # correctamente. Costo real medido (modelo ya cargado, sin contar
    # la descarga): 0.35s (tiny) vs 1.19s (small) por transcripción —
    # aceptable para un audio de pocos segundos, incluso llamado cada
    # ~2.5s durante la transcripción en vivo. Costo en disco: 464MB vs
    # 75MB — la razón real por la que no se sube directo a "medium"/
    # "large" sin evidencia de que también haga falta.
    model_size: str = "small"
    # BUG REAL ENCONTRADO EN USO (2026-09-22): con language=None
    # (auto-detección), un audio CORTO (una sola palabra, "hola") le da
    # a Whisper muy poca señal para adivinar el idioma de forma
    # confiable — confirmado en vivo: detectó "pl" (polaco) con apenas
    # 36% de confianza y transcribió basura ("Do ja."), en vez de
    # "Hola.". Forzando language="es" (igual que el resto del proyecto,
    # ver AudioGenConfig.voice_model = "es_ES-davefx-medium" más abajo)
    # el mismo audio transcribe correcto. Auto-detección solo tiene
    # sentido con audio largo (varios segundos) donde hay señal real
    # para adivinar — acá el caso de uso típico (transcripción en vivo
    # por micrófono, frases cortas) es justamente el peor escenario
    # para esa función.
    language: str | None = "es"


class VisionConfig(BaseModel):
    backend: Literal["local"] = "local"
    # BUG REAL ENCONTRADO EN USO: NO reusar llm.base_url — ese campo
    # cambia cuando el usuario activa un perfil de nube (p.ej. Groq,
    # ver LLMConfig más arriba), y esta herramienta necesita hablar
    # SIEMPRE con el Ollama LOCAL (el modelo de visión corre ahí, no en
    # la nube), sin importar qué proveedor esté configurado para el
    # modelo de lenguaje del agente (llm.provider).
    base_url: str = "http://localhost:11434"
    # Modelo de Ollama con soporte de visión (necesita `ollama pull
    # minicpm-v` u otro modelo de visión — no se descarga solo, a
    # diferencia de los demás modelos multimodales de este archivo que
    # sí se auto-bajan la primera vez que se usan). BUG REAL ENCONTRADO
    # EN USO: llama3.2-vision (arquitectura "mllama") no carga en
    # Ollama >=0.30.0 — regresión conocida, sin arreglo todavía (ver
    # github.com/ollama/ollama/issues/16547). llava:13b sí cargaba, pero
    # se negaba a tareas legítimas (transcribir texto de una imagen,
    # identificar un logo) — ver config.yaml para la comparación en vivo
    # contra 4 candidatos que motivó el cambio a minicpm-v (2026-09-22).
    model: str = "minicpm-v"


class OCRConfig(BaseModel):
    """
    Extracción de texto de una imagen vía un pipeline de OCR DEDICADO
    (detección + reconocimiento de caracteres, `rapidocr` sobre
    ONNXRuntime) en vez de pedirle a un modelo de visión-lenguaje que
    "describa" el texto. BUG REAL ENCONTRADO EN USO (2026-09-22):
    llava:13b (multimodal.vision.model de ese momento) se negaba a
    transcribir texto de una imagen subida por el usuario ("no puedo
    ayudarte... no en la transcripción directa de textos específicos");
    minicpm-v (el reemplazo elegido para multimodal.vision) sí lo
    intentaba, pero en una foto de una pantalla con texto técnico denso
    (CPU-Z) inventó una sección de RAM COMPLETA con números de parte
    falsos que no aparecen en ningún lado de la imagen — un modelo
    generativo puede alucinar contenido nuevo, un pipeline de OCR
    clasificatorio no: como mucho lee mal un carácter (p.ej. "i3" como
    "13"), nunca inventa una sección entera. Evaluado en vivo contra la
    MISMA imagen real (letras de "Toy Soldiers" de Martika, mal
    identificada antes como canción de The Cure): resultado exacto,
    línea por línea. También contra la foto de CPU-Z: todos los números
    reales correctos (socket 1356, no el 1366 inventado; L1/L2 cache
    reales, no los inventados), sin la sección de RAM fabricada.

    rapidocr (no paddleocr/paddlepaddle directo) porque paddlepaddle no
    tiene build para Python 3.14 (el que usa este proyecto) — ni
    siquiera hay wheel publicado en PyPI para cp314 todavía. rapidocr
    reimplementa los MISMOS modelos PP-OCR (pesos y arquitectura
    idénticos) sobre ONNXRuntime, que sí soporta 3.14.
    """
    lang_type: str = "latin"          # ver rapidocr.LangRec — "latin" cubre el alfabeto usado en español/inglés
    ocr_version: str = "PP-OCRv5"     # ver rapidocr.OCRVersion
    model_type: str = "mobile"        # ver rapidocr.ModelType — liviano, evaluado en vivo, suficiente para texto impreso/pantalla


class ImageEditingConfig(BaseModel):
    artifact_dir: str = "data/artifacts/images_edited"
    # Inpainting real con IA (operación "inpaint"): modelo de difusión
    # COMPLETO (no distilado como sd-turbo) — mucho más lento en CPU,
    # del orden de minutos por edición, no segundos. guidance_scale=7.5
    # es el CFG estándar de SD (a diferencia de sd-turbo, que corre con 0).
    inpaint_model: str = "runwayml/stable-diffusion-inpainting"
    inpaint_num_inference_steps: int = 25
    inpaint_guidance_scale: float = 7.5


class ImageCompositionConfig(BaseModel):
    artifact_dir: str = "data/artifacts/images_composed"


class UploadsConfig(BaseModel):
    artifact_dir: str = "data/artifacts/uploads"
    max_size_mb: int = 20


class MultimodalConfig(BaseModel):
    image: ImageGenConfig = ImageGenConfig()
    audio: AudioGenConfig = AudioGenConfig()
    video: VideoGenConfig = VideoGenConfig()
    stt: STTConfig = STTConfig()
    vision: VisionConfig = VisionConfig()
    ocr: OCRConfig = OCRConfig()
    image_editing: ImageEditingConfig = ImageEditingConfig()
    composition: ImageCompositionConfig = ImageCompositionConfig()
    uploads: UploadsConfig = UploadsConfig()


class ResourceBrokerConfig(BaseModel):
    """
    ImageService/AudioService/STTService (tool_integration/services.py) cargan
    su modelo perezosamente pero nunca lo descargaban — BUG REAL
    ENCONTRADO EN USO: en una máquina sin GPU (todo corre en CPU), un
    pipeline de varios GB se queda en RAM para siempre una vez usado,
    compitiendo con Ollama por la misma RAM del sistema — confirmado en
    logs/agent.log: Ollama quedaba con "Connection refused" 1-2 minutos
    justo después de generar una imagen. Ver kernel/broker/resource_broker.py.
    """
    idle_timeout_seconds: int = 300
    min_available_ram_mb: int = 2048
    # Timeout PROPIO (más largo) para el modelo de chat de Ollama —
    # diagnóstico de lentitud (2026-08-23, ver docs/HISTORY.md): con el
    # timeout general de 300s, el modelo de chat se descargaba tan
    # seguido como los pipelines pesados de imagen/audio/STT (que sí
    # conviene liberar rápido, son varios GB cada uno) — pero es chico
    # (~3-4GB) y se usa mucho más seguido, así que conviene mantenerlo
    # cargado más tiempo. NUNCA afecta el chequeo de RAM baja (ver
    # ResourceBroker.evict_idle_and_pressured): ante presión real de
    # memoria, se libera igual que cualquier otro recurso, sin
    # excepción — esto solo cambia CUÁNTO tiempo de inactividad
    # tolera antes de liberarse por reloj.
    ollama_idle_timeout_seconds: int = 1800
    # BUG REAL ENCONTRADO EN USO (2026-08-28): evict_idle_and_pressured()
    # solo se llamaba en dos momentos puntuales (antes de un /chat, antes
    # de cargar un pipeline pesado) — nunca por su cuenta. Dos caídas
    # reales pasaron con NINGÚN pedido nuevo a kal disparando ese chequeo
    # mientras la RAM se agotaba por otra causa (una suite de tests
    # corriendo en paralelo) — nada evictaba nada hasta que el OOM
    # killer del sistema operativo actuó a ciegas. Este intervalo dispara
    # el MISMO chequeo (misma lógica, sin cambios) de forma periódica,
    # independiente del tráfico real — ver agent_core/orchestrator.py.
    pressure_check_interval_seconds: int = 30


class ConversationEngineConfig(BaseModel):
    """
    Primer paso opcional de /chat (ver agent_core/conversation_engine.py):
    un modelo CHICO y siempre local clasifica intención/capacidades
    antes de correr el planner/agent_loop completo — si la confianza es
    baja, responde de inmediato con una aclaración sin gastar cómputo
    en el pipeline pesado. Validado empíricamente (2026-07-21) contra
    qwen2.5:3b, gemma3:4b y llama3.2:3b — qwen2.5:3b fue el más
    confiable (formato + semántica) de los tres.
    """
    enabled: bool = True
    # Mismo mecanismo que LLMConfig.provider, pero un slot de Runtime
    # Manager PROPIO y separado del chat principal (ver
    # agent_core/conversation_engine.py) — nunca pensado para apuntar a
    # un proveedor en la nube real, sino para no asumir que el backend
    # local hable específicamente el formato nativo de Ollama.
    # "openai_compatible" acá sirve para un backend local alternativo
    # que hable ese wire format (LM Studio, vLLM, llama.cpp server).
    provider: Literal["ollama", "openai_compatible"] = "ollama"
    # NUNCA reusar llm.base_url — mismo motivo que VisionConfig.base_url:
    # ese campo cambia si el usuario activa un proveedor en la nube, y
    # este modelo tiene que seguir siendo local siempre.
    base_url: str = "http://localhost:11434"
    # Solo aplica con provider="openai_compatible" y si ese backend local
    # exige autenticación (poco común) — casi siempre queda sin usar.
    api_key: str | None = None
    model: str = "qwen2.5:3b"
    # Por debajo de esto, se trata la respuesta como "necesita
    # aclaración" y NUNCA se corre el agente completo.
    confidence_threshold: float = 0.5
    # BUG REAL ENCONTRADO EN USO (2026-07-25): sin fijar esto, Ollama usaba
    # su temperature default (alto) para una tarea de CLASIFICACIÓN
    # estructurada — el mismo pedido exacto ("crea una naranja") devolvía
    # confidence=0.9 en una llamada y <0.5 en la siguiente, cruzando
    # confidence_threshold de forma no determinística ("a veces genera,
    # a veces no" para pedidos idénticos). Bajo pero no cero: deja algo
    # de margen sin la variabilidad alta que rompía la consistencia.
    temperature: float = 0.1


class ToolNeedClassifierConfig(BaseModel):
    """
    Clasificador local (TF-IDF + regresión logística, sin LLM) que
    decide "¿este mensaje necesita alguna herramienta?" — ver
    agent_core/tool_need_classifier.py. Generaliza get_trivial_reply()
    (coincidencia EXACTA de un puñado de saludos, kal-in issue #4) a
    cualquier mensaje conversacional. Dataset bootstrap chico y curado
    a mano (agent_core/tool_need_classifier_data.jsonl) — ver ese
    archivo y scripts/train_tool_need_classifier.py para el detalle y
    las limitaciones honestas.
    """
    enabled: bool = True
    # confidence_threshold=0.75, no 0.9: con este dataset chico,
    # predict_proba() nunca supera 0.9 ni para casos obvios como "hola"
    # (daba 0.61 con la regularización default) — confirmado en vivo
    # antes de fijar este valor. 0.75 sí separa bien en la práctica
    # (validado contra frases NUEVAS, fuera del dataset de entrenamiento)
    # sin que ningún caso real de "necesita herramienta" se acerque a
    # cruzarlo. Solo aplica cuando el clasificador predice needs_tool=False
    # — nunca fuerza lo contrario (ver el diseño asimétrico en chat.py).
    confidence_threshold: float = 0.75
    # Modelo usado por AgentLoop.answer_directly() (ver agent_core/routers/chat.py)
    # — DISTINTO de conversation_engine.model a propósito. Evaluado
    # empíricamente (2026-09-22) contra qwen2.5:3b para este rol
    # específico: restraint perfecto en vivo (0/7 casos de prueba
    # llamaron una herramienta, sin tools disponibles de por medio de
    # todos modos) y más chico/rápido (1.7B vs 3B, ~0.4-2.4s con
    # think=false, que ya aplica siempre — ver OllamaClient.chat()).
    # NO se adoptó también para conversation_engine.model/classify():
    # ahí mismo mostró sub-confianza en intents claros (confidence=0.0
    # para "ejecutá este código") y confusión semántica
    # (speech-to-text vs text-to-speech) — evidencia real, no supuesta,
    # de que no es un reemplazo limpio para ESE rol más exigente.
    answer_model: str = "qwen3:1.7b"     # necesita `ollama pull qwen3:1.7b`


class SandboxConfig(BaseModel):
    network_mode: Literal["none", "bridge"] = "none"
    memory_limit_mb: int = 512
    cpu_limit: float = 1.0
    timeout_seconds: int = 30
    pids_limit: int = 64
    filesystem: str = "read_only_except_workspace"
    # HALLAZGO REAL DE AUDITORÍA EXTERNA (B-3 en kal, 2026-09-27,
    # portado acá vía scripts/check_kernel_drift.py): el workdir
    # temporal de cada ejecución (ver DockerSandboxRunner.run()) usaba
    # SIEMPRE tempfile.gettempdir() implícito, sin forma de cambiarlo.
    # Si el daemon de Docker vive en otro mount namespace que este
    # proceso (Docker rootless, Docker Desktop, DOCKER_HOST remoto), el
    # bind mount apunta a un directorio que el daemon simplemente no ve
    # — TODA ejecución falla con un error que parece un bug del código
    # de la skill ("can't open file '/workspace/main.py'"), no lo que
    # realmente es: un problema de topología. None = comportamiento de
    # siempre (tempfile.gettempdir()); un operador cuyo Docker no ve el
    # /tmp de este proceso puede apuntar esto a una ruta que sí sea
    # visible para ambos.
    workdir_root: str | None = None
    # Si está en True y este proceso corre como root (uid 0), el sandbox
    # RECHAZA ejecutar: `run()` fija user=uid:gid, así que el contenedor
    # heredaría root. Apagado por defecto porque correr kal dentro de un
    # contenedor (PID 1 suele ser root) es un caso legítimo; encendido donde
    # kal corre como servicio en un host. Ver _rechazo_por_root().
    refuse_root: bool = False


class ToolIntegrationConfig(BaseModel):
    allow_dynamic_tool_creation: bool = True
    require_human_approval_for: list[str] = Field(default_factory=list)


class PermissionCascadeConfig(BaseModel):
    """
    Cascada de permisos de varios niveles (ver sdk/permissions.py::
    PermissionCascade) — "más restrictivo gana". Strings planos (no el enum
    Permission) para no acoplar utils/config.py a tool_integration, mismo
    criterio que ToolIntegrationConfig.require_human_approval_for de arriba.

    - globally_denied: techo del sistema entero. Nadie por debajo (ningún
      nivel de confianza, ninguna sesión) puede otorgar un permiso que esté
      acá, pase lo que pase.
    - trust_tier_caps: techo por CÓMO se registró la herramienta (nunca por
      lo que la propia herramienta se autodeclare — ver
      sdk/permissions.py::trust_tier_for(), que decide el tier
      por el tipo del wrapper en el registry, no por un campo leído del
      manifiesto). "agent" ya alineado con
      tool_integration.require_human_approval_for: no bloquea nada que hoy
      no pase igual por esa aprobación humana. "skill" es deliberadamente
      el techo más bajo — una skill de terceros parte sin red ni escritura
      por defecto, aunque su propio manifest declare requires_network=True;
      hace falta subir esto acá explícitamente para habilitarlo de verdad.
    """
    # VULNERABILIDAD REAL ENCONTRADA EN AUDITORÍA EXTERNA (Likay-OS,
    # 2026-09-26), A-5: vacío por defecto significaba que el ÚNICO
    # techo real para docker/camera/microphone/clipboard era
    # trust_tier_caps["system"] — si trust_tier_for() alguna vez
    # clasifica mal una herramienta (o una futura herramienta de
    # primera parte declara uno de estos permisos sin necesitarlo de
    # verdad), no había ninguna segunda barrera independiente. HOY
    # ninguna herramienta real declara estos 4 permisos (confirmado por
    # grep en todo tool_integration/kernel/sdk) — este default no
    # bloquea nada existente, cierra la puerta a que algo lo haga sin
    # que alguien lo saque explícitamente de esta lista a propósito.
    globally_denied: list[str] = Field(
        default_factory=lambda: ["docker", "camera", "microphone", "clipboard"]
    )
    trust_tier_caps: dict[str, list[str]] = Field(default_factory=lambda: {
        "system": ["filesystem_read", "filesystem_write", "network", "browser",
                   "gpu", "camera", "microphone", "clipboard", "docker"],
        "agent": ["filesystem_read", "filesystem_write", "network"],
        "skill": ["filesystem_read"],
    })


class FilesystemAccessConfig(BaseModel):
    """
    Política del Permission Manager de filesystem (ver
    kernel/permissions/filesystem_access_manager.py) — ORTOGONAL a
    PermissionCascadeConfig de arriba: aquella decide "¿esta herramienta
    puede pedir tocar el filesystem en absoluto?" (FILESYSTEM_READ/WRITE
    por nivel de confianza); esta decide "¿esta acción concreta, en este
    alcance concreto, se auto-permite o necesita un humano?".

    `auto_allow`: alcance -> acciones que se auto-permiten sin pedir
    aprobación (siempre que la propia PermissionCascade ya haya
    otorgado FILESYSTEM_WRITE). Fail-safe por diseño: cualquier
    combinación scope/acción que NO esté listada acá requiere
    aprobación humana explícita — nunca al revés. Default: crear/
    modificar dentro del workspace (el caso de menor riesgo, el único
    que ejercita hoy el agente IDE de VS Code) — todo lo demás (borrar/
    renombrar en el workspace, cualquier acción en home/external)
    requiere aprobación.
    """
    auto_allow: dict[str, list[str]] = Field(default_factory=lambda: {
        "workspace": ["create", "modify"],
    })


class SelfModificationConfig(BaseModel):
    # Opt-in explícito, leído por SelfModificationManager.propose()
    # (agent_core/self_modification.py) como el primer chequeo, antes de
    # cualquier otra validación: en false, rechaza cualquier propuesta
    # sin tocar disco ni correr un solo test.
    enabled: bool = False
    scope: Literal["peripheral_only", "none"] = "peripheral_only"
    requires_human_review: list[str] = Field(default_factory=list)
    auto_rollback_on_regression: bool = True

    def is_core_path(self, path: str) -> bool:
        """
        Determina si una ruta pertenece al núcleo protegido.
        Usado por agent_core/orchestrator.py para bloquear self-modification
        autónoma sobre estos módulos, sin excepción.
        """
        return any(path.startswith(p.rstrip("*")) for p in self.requires_human_review)


class AuditConfig(BaseModel):
    log_path: str = "logs/audit.log"
    immutable: bool = True


class SigningConfig(BaseModel):
    key_dir: str = "data/keys"


class BrowserConfig(BaseModel):
    headless: bool = True
    timeout_seconds: int = 30
    # Deny-by-default (mismo principio que sandbox.network_mode="none"):
    # vacío significa que NINGÚN dominio está permitido todavía. BrowserTool
    # existe y queda registrada, pero no navega a ningún lado hasta que se
    # agreguen dominios explícitos acá — nunca "abierto por default".
    allowed_domains: list[str] = Field(default_factory=list)
    artifact_dir: str = "data/artifacts/browser"
    user_agent: str = "kal-browser-agent/1.0"


class DownloadsConfig(BaseModel):
    """
    Política de tool_integration/download_manager.py (Artifact
    Service — descarga real de recursos, hoy solo imágenes, ver
    tool_integration/adapters/vscode_files.py::ImportResourceTool).
    Deliberadamente SEPARADA de BrowserConfig aunque comparta el
    espíritu deny-by-default: semántica distinta (sin JS/cookies, con
    tope de tamaño real) — un dominio confiable para navegar
    interactivamente no implica confiar en descargar binarios de ahí,
    y viceversa.
    """
    allow_http: bool = False  # solo https por default — una respuesta http puede alterarse en tránsito
    allowed_domains: list[str] = Field(default_factory=list)  # deny-by-default, igual que browser.allowed_domains
    max_size_mb: int = 10
    # Usado por tool_integration/services.py::DownloadService (Kernel
    # Service Bus) — donde ImportResourceTool guarda su resultado como
    # una PROPUESTA sin tocar disco, DownloadService sí necesita un
    # directorio propio: su consumidor es una Skill aislada, que recibe
    # el archivo como artifact://, mismo patrón que
    # multimodal.image.artifact_dir.
    artifact_dir: str = "data/artifacts/downloads"


class TextFileConfig(BaseModel):
    """
    Política de tool_integration/adapters/text_file.py (CreateTextFileTool)
    — genera un archivo de texto/documento real y descargable (poemas,
    notas, listas), mismo patrón de artifact_dir que imagen/audio/video.
    """
    artifact_dir: str = "data/artifacts/text_files"
    # Tope generoso pero real — evita que un pedido mal interpretado (o
    # adversarial) genere un archivo desproporcionadamente grande.
    max_length_chars: int = 100_000


class AgentConfig(BaseModel):
    name: str = "kal"
    max_concurrent_tasks: int = 4


class ContextConfig(BaseModel):
    # Cuántos turnos previos de la sesión se mandan al LLM en cada
    # llamada — ver agent_core/context_service.py. Antes no había
    # ningún límite (se mandaba TODO el historial de la sesión);
    # alcance mecánico, sin resumen todavía.
    max_recent_turns: int = 8


class Settings(BaseModel):
    schema_version: int
    agent: AgentConfig
    llm: LLMConfig = LLMConfig()
    runtimes: RuntimesConfig = RuntimesConfig()
    memory: MemoryConfig
    error_handling: ErrorHandlingConfig
    multimodal: MultimodalConfig = MultimodalConfig()
    resource_broker: ResourceBrokerConfig = ResourceBrokerConfig()
    conversation_engine: ConversationEngineConfig = ConversationEngineConfig()
    tool_need_classifier: ToolNeedClassifierConfig = ToolNeedClassifierConfig()
    context: ContextConfig = ContextConfig()
    sandbox: SandboxConfig
    tool_integration: ToolIntegrationConfig
    permissions: PermissionCascadeConfig = PermissionCascadeConfig()
    filesystem_access: FilesystemAccessConfig = FilesystemAccessConfig()
    downloads: DownloadsConfig = DownloadsConfig()
    self_modification: SelfModificationConfig
    audit: AuditConfig
    signing: SigningConfig = SigningConfig()
    browser: BrowserConfig = BrowserConfig()
    text_files: TextFileConfig = TextFileConfig()


def load_settings(path: str | Path = "config/config.yaml") -> Settings:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return Settings.model_validate(raw)


# Instancia global cargada una vez al arrancar el proceso.
# Otros módulos deben importar `settings` de aquí, no releer el YAML.
settings = load_settings()
