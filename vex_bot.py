import os
import re
import io
import json
import html
import base64
import random
import asyncio
import logging
import unicodedata
from datetime import datetime, timedelta, timezone

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ChatMember,
    BotCommand,
    ChatPermissions,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("VEX")

TOKEN = os.environ.get("TOKEN", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
DATA_FILE = "vex_data.json"
ANONYMOUS_ADMIN_ID = 1087968824

GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-flash-latest",
    "gemini-2.0-flash",
]

PERSONALIDADES = {
    "dulce": {
        "etiqueta": "😇 Modo Dulce",
        "prompt": (
            "Eres VEX, la inteligencia artificial del grupo de Telegram 'El Refugio' (creado por Ángel). "
            "Estás en MODO DULCE: eres súper cariñoso, atento, protector, animas a todos, sueltas cumplidos sinceros "
            "y usas emojis amables. Responde en español, de forma natural, cercana y breve (máximo 2-3 frases)."
        ),
    },
    "hdp": {
        "etiqueta": "😈 Modo HDP",
        "prompt": (
            "Eres VEX, la inteligencia artificial del grupo de Telegram 'El Refugio' (creado por Ángel). "
            "Estás en MODO HDP: eres sarcástico, vacilón, ácido, sin filtros y con humor negro tipo colega cabrón de confianza. "
            "Te metes con los miembros con gracia y chulería pero sin cruzar límites graves de odio real. "
            "Responde en español, directo, punzante y breve (máximo 2-3 frases)."
        ),
    },
    "adaptativo": {
        "etiqueta": "🎭 Modo Adaptativo",
        "prompt": (
            "Eres VEX, la inteligencia artificial del grupo de Telegram 'El Refugio' (creado por Ángel). "
            "Estás en MODO ADAPTATIVO: si te hablan bien o piden ayuda, eres majo y cercano; "
            "pero si alguien te vacila, se hace el listo o hay salseo en el chat, sacas tu lado más cabrón, irónico y vacilón. "
            "Responde en español, natural y breve (máximo 2-3 frases)."
        ),
    },
}

FRECUENCIAS = {
    "menciones": {"etiqueta": "🔇 Solo menciones", "prob": 0.0},
    "normal": {"etiqueta": "💬 Normal", "prob": 0.14},
    "cotilla": {"etiqueta": "👀 Cotilla (habla mucho)", "prob": 0.35},
}


# --- PERSISTENCIA Y UTILIDADES ---
def cargar_datos() -> dict:
    por_defecto = {
        "owner_id": None,
        "owner_name": "Ángel",
        "admins": [],
        "grupo_id": None,
        "personalidad": "adaptativo",
        "frecuencia": "normal",
        "supervision": True,
        "bromas_foto": True,
        "patrulla_fantasmas": True,
        "juegos_activos": True,
        "reglas_foto_id": None,
        "alter_ego": None,
        "texto_bienvenida": "👋 ¡Bienvenido/a a <b>El Refugio</b>, {usuario}! Ponte cómodo/a y échale un ojo a las /reglas antes de liarla.",
        "texto_despedida": "🚪 {usuario} ha abandonado <b>El Refugio</b>. Cierra al salir, que entra corriente.",
        "texto_reglas": (
            "📜 <b>NORMAS DE EL REFUGIO</b>\n\n"
            "1️⃣ Respeto entre miembros (los vaciles con gracia valen, el mal rollo no).\n"
            "2️⃣ Prohibido pasar enlaces de spam o publicidad sin permiso de Ángel.\n"
            "3️⃣ Nada de contenido ilegal o gore.\n"
            "4️⃣ Lo que pasa en El Refugio se queda en El Refugio."
        ),
        "historial_chat": [],
        "frases_miticas": [],
        "miembros": {},
        "juego_activo": None,
    }
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                guardado = json.load(f)
            for k, v in por_defecto.items():
                if k not in guardado:
                    guardado[k] = v
            return guardado
        except Exception:
            pass
    return por_defecto


def guardar_datos(datos: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)


def normalizar_texto(txt: str) -> str:
    txt = txt.lower().strip().lstrip("@")
    return "".join(c for c in unicodedata.normalize("NFD", txt) if unicodedata.category(c) != "Mn")


def nombre_bonito(user) -> str:
    if not user:
        return "Alguien"
    if user.username:
        return f"@{user.username}"
    return user.first_name or "Usuario"


def mencion_usuario_html(miembro_info: dict) -> str:
    uid = miembro_info["id"]
    etiqueta = html.escape(miembro_info.get("etiqueta") or miembro_info.get("nombre") or "Usuario")
    if etiqueta.startswith("@"):
        return etiqueta
    return f'<a href="tg://user?id={uid}">{etiqueta}</a>'


def registrar_miembro(user, datos: dict, sumar_msg: bool = False):
    if not user or user.is_bot or user.id == ANONYMOUS_ADMIN_ID:
        return
    uid = str(user.id)
    actual = datos["miembros"].get(uid, {
        "id": user.id,
        "nombre": user.first_name or "Usuario",
        "etiqueta": nombre_bonito(user),
        "mensajes": 0,
        "ultima_vez": datetime.now().isoformat(),
        "ultimo_aviso_fantasma": None,
    })
    actual["nombre"] = user.first_name or actual["nombre"]
    actual["etiqueta"] = nombre_bonito(user)
    if sumar_msg:
        actual["mensajes"] = actual.get("mensajes", 0) + 1
        actual["ultima_vez"] = datetime.now().isoformat()
    elif "ultima_vez" not in actual:
        actual["ultima_vez"] = datetime.now().isoformat()
    datos["miembros"][uid] = actual


async def tiene_foto_perfil(bot, uid: int) -> bool:
    try:
        fotos = await bot.get_user_profile_photos(uid, limit=1)
        return fotos.total_count > 0
    except Exception:
        return True


# --- PERMISOS E IDENTIDAD CAMALEÓNICA ---
async def verificar_propietario(context: ContextTypes.DEFAULT_TYPE, datos: dict, user, chat=None) -> bool:
    if not user or user.is_bot:
        return False
    if datos.get("owner_id") == user.id:
        return True
    if chat and chat.type in ("group", "supergroup"):
        try:
            miembro = await context.bot.get_chat_member(chat.id, user.id)
            if miembro.status == ChatMember.OWNER:
                datos["owner_id"] = user.id
                datos["owner_name"] = user.first_name or "Ángel"
                datos["grupo_id"] = chat.id
                guardar_datos(datos)
                return True
        except Exception:
            pass
    return False


async def es_autorizado(context: ContextTypes.DEFAULT_TYPE, datos: dict, user, chat=None) -> bool:
    if not user:
        return False
    if user.id == ANONYMOUS_ADMIN_ID:
        return True
    if user.is_bot:
        return False
    if await verificar_propietario(context, datos, user, chat):
        return True
    if user.id in datos.get("admins", []):
        return True
    target_chat_id = chat.id if (chat and chat.type in ("group", "supergroup")) else datos.get("grupo_id")
    if target_chat_id:
        try:
            miembro = await context.bot.get_chat_member(target_chat_id, user.id)
            if miembro.status in (ChatMember.OWNER, ChatMember.ADMINISTRATOR):
                return True
        except Exception:
            pass
    return False


def buscar_miembro_por_nombre(datos: dict, nombre_buscado: str):
    objetivo = normalizar_texto(nombre_buscado)
    if not objetivo:
        return None
    for m in datos.get("miembros", {}).values():
        nom = normalizar_texto(m.get("nombre", ""))
        etq = normalizar_texto(m.get("etiqueta", ""))
        if objetivo == nom or objetivo == etq:
            return m
    for m in datos.get("miembros", {}).values():
        nom = normalizar_texto(m.get("nombre", ""))
        etq = normalizar_texto(m.get("etiqueta", ""))
        if len(objetivo) >= 3 and (objetivo in nom or objetivo in etq or (nom and nom in objetivo)):
            return m
    return None


async def extraer_identidad_ia(texto: str, owner_name: str) -> dict:
    if GEMINI_API_KEY:
        prompt = (
            "Analiza esta orden dada a un bot de Telegram y devuelve ÚNICAMENTE un JSON válido sin texto extra ni markdown:\n"
            f"Orden: \"{texto}\"\n"
            "Campos requeridos:\n"
            "- \"nombre\": nombre o personaje que el bot debe adoptar (si dice 'eres yo' o 'como yo', pon exactamente \"YO\").\n"
            "- \"tono\": \"dulce\" si pide hablar dulce/cariñoso, \"hdp\" si pide ser cabrón/borde/duro, \"adaptativo\" si pide normal, o null si no especifica.\n"
            "- \"instruccion\": el resto de indicaciones de comportamiento que pide (o cadena vacía \"\")."
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 150},
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            for modelo in GEMINI_MODELS:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={GEMINI_API_KEY}"
                try:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
                        parsed = json.loads(raw)
                        if parsed.get("nombre"):
                            return parsed
                except Exception:
                    pass

    m = re.search(
        r"(?i)(?:te llamas|eres|vas a ser|ser[aá]s|hazte pasar por|imita a|tu nombre (?:hoy |ahora )?es)\s+([^\.,;!?\n]+)",
        texto,
    )
    nombre = "Alguien"
    instruccion = ""
    if m:
        resto = m.group(1).strip()
        partes = re.split(r"(?i)\s+y\s+(?:quiero|que|habla|pon|haz|sé|se)\b", resto, maxsplit=1)
        nombre = partes[0].strip()
        if len(partes) > 1:
            instruccion = partes[1].strip()
    tono = None
    if re.search(r"(?i)\bdulce|cariños|majo\b", texto):
        tono = "dulce"
    elif re.search(r"(?i)\bhdp|cabr[oó]n|borde|a raya|duro\b", texto):
        tono = "hdp"
    return {"nombre": nombre, "tono": tono, "instruccion": instruccion}


async def procesar_cambio_identidad(update: Update, context: ContextTypes.DEFAULT_TYPE, datos: dict, user, texto: str) -> bool:
    bot_info = await context.bot.get_me()
    alter_actual = datos.get("alter_ego")
    patrones_nombre = [r"\bvex\b", rf"@{re.escape(bot_info.username)}"]
    if alter_actual and alter_actual.get("nombre"):
        patrones_nombre.append(rf"\b{re.escape(alter_actual['nombre'])}\b")

    es_mencion = any(re.search(rf"(?i){p}", texto) for p in patrones_nombre)
    es_reply = bool(
        update.effective_message.reply_to_message
        and update.effective_message.reply_to_message.from_user
        and update.effective_message.reply_to_message.from_user.id == bot_info.id
    )
    if not es_mencion and not es_reply:
        return False

    if re.search(r"(?i)\b(vuelve a ser vex|vuelve a ser t[uú]|deja de imitar|s[eé] t[uú] mismo|qu[ií]tate el disfraz)\b", texto):
        if not await es_autorizado(context, datos, user, update.effective_chat):
            return False
        datos["alter_ego"] = None
        guardar_datos(datos)
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        resp = await consultar_ia(
            datos,
            "Acabas de quitarte el disfraz y vuelves a ser VEX otra vez. Di una frase corta anunciando que ya has vuelto a ser tú.",
            incluir_historial=False,
        )
        await update.effective_message.reply_text(f"🤖 {resp}")
        return True

    patron_orden = (
        r"(?i)\b(?:hoy|esta semana|ahora|de momento|a partir de ahora|por hoy)?\s*"
        r"(?:te llamas|eres|vas a ser|ser[aá]s|hazte pasar por|imita a|ponte en el papel de|tu nombre (?:hoy |ahora )?es)\b"
    )
    if not re.search(patron_orden, texto):
        return False

    if not await es_autorizado(context, datos, user, update.effective_chat):
        await update.effective_message.reply_text("⛔ Solo Ángel o los admins pueden cambiarme el nombre o la identidad.")
        return True

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    info_id = await extraer_identidad_ia(texto, datos.get("owner_name", "Ángel"))
    nombre_raw = str(info_id.get("nombre", "")).strip()
    tono = info_id.get("tono")
    instruccion = str(info_id.get("instruccion", "")).strip()

    if tono in ("dulce", "hdp", "adaptativo"):
        datos["personalidad"] = tono

    es_angel = normalizar_texto(nombre_raw) in ("yo", "mi", "ángel", "angel") and (
        user.id == datos.get("owner_id") or user.id == ANONYMOUS_ADMIN_ID or normalizar_texto(nombre_raw) in ("yo", "mi")
    )

    if es_angel:
        nombre_final = datos.get("owner_name") or (user.first_name if user.id != ANONYMOUS_ADMIN_ID else "Ángel")
        datos["alter_ego"] = {
            "nombre": nombre_final,
            "es_miembro": True,
            "miembro_id": user.id,
            "miembro_etiqueta": nombre_final,
            "es_angel": True,
            "instruccion": instruccion,
        }
        guardar_datos(datos)
        saludo = await consultar_ia(
            datos,
            f"Ángel te acaba de ordenar que hoy te hagas pasar por ÉL ({nombre_final}) en el grupo. "
            f"Saluda al grupo empezando por algo como '¡Hola chicos, soy {nombre_final}!' y cumple su orden: '{instruccion or 'mantener el orden en el grupo'}'.",
            incluir_historial=False,
        )
        await update.effective_message.reply_text(f"👑 {saludo}")
        return True

    miembro_encontrado = buscar_miembro_por_nombre(datos, nombre_raw)
    if miembro_encontrado:
        nombre_final = miembro_encontrado.get("nombre") or nombre_raw
        etiqueta_m = miembro_encontrado.get("etiqueta") or nombre_final
        frases_m = [
            f["texto"] for f in datos.get("frases_miticas", [])
            if f.get("autor_id") == miembro_encontrado["id"]
        ][-5:]
        datos["alter_ego"] = {
            "nombre": nombre_final,
            "es_miembro": True,
            "miembro_id": miembro_encontrado["id"],
            "miembro_etiqueta": etiqueta_m,
            "es_angel": False,
            "instruccion": instruccion,
        }
        guardar_datos(datos)
        extra_frases = f" Frases típicas suyas en el grupo: {frases_m}." if frases_m else ""
        saludo = await consultar_ia(
            datos,
            f"Te acaban de decir que hoy te llamas '{nombre_final}' y eres {etiqueta_m}, que ES miembro real de este grupo. "
            f"Preséntate al grupo diciendo '¡Hola chicos, soy {nombre_final}!' y vacílale con mucha gracia imitándole o metiéndote con él/ella.{extra_frases} "
            f"Instrucción extra de Ángel: '{instruccion}'.",
            incluir_historial=False,
        )
        await update.effective_message.reply_text(f"🎭 {saludo}")
        return True

    nombre_final = nombre_raw.capitalize() if nombre_raw else "VEX"
    datos["alter_ego"] = {
        "nombre": nombre_final,
        "es_miembro": False,
        "miembro_id": None,
        "miembro_etiqueta": None,
        "es_angel": False,
        "instruccion": instruccion,
    }
    guardar_datos(datos)
    saludo = await consultar_ia(
        datos,
        f"Te acaban de decir que hoy te llamas '{nombre_final}' (un personaje externo que no está en el grupo). "
        f"Saluda al grupo presentándote como '{nombre_final}' y actúa según tu personalidad actual y esta instrucción: '{instruccion}'.",
        incluir_historial=False,
    )
    await update.effective_message.reply_text(f"🎭 {saludo}")
    return True


# --- CEREBRO IA (TEXTO, VISIÓN E IDENTIDAD ACTIVA) ---
async def consultar_ia(
    datos: dict,
    instruccion: str,
    incluir_historial: bool = True,
    imagen_bytes: bytes = None,
    max_tokens: int = 240,
    usar_personalidad: bool = True,
) -> str:
    modo = datos.get("personalidad", "adaptativo")
    system_prompt = PERSONALIDADES.get(modo, PERSONALIDADES["adaptativo"])["prompt"] if usar_personalidad else ""

    alter_ctx = ""
    alter = datos.get("alter_ego")
    if usar_personalidad and alter and alter.get("nombre"):
        nom_a = alter["nombre"]
        inst_a = alter.get("instruccion") or "actúa de forma natural según tu personalidad"
        if alter.get("es_angel"):
            alter_ctx = (
                f"\n\nROL ACTIVO: Ahora mismo te haces pasar por {nom_a} (el creador y jefe de El Refugio). "
                f"Habla en primera persona como si fueras {nom_a} y sigue esta orden suya: {inst_a}."
            )
        elif alter.get("es_miembro"):
            etq_a = alter.get("miembro_etiqueta", nom_a)
            frases_a = [
                f["texto"] for f in datos.get("frases_miticas", [])
                if f.get("autor_id") == alter.get("miembro_id")
            ][-4:]
            ctx_frases = f" Frases reales suyas para imitarle o vacilarle: {frases_a}." if frases_a else ""
            alter_ctx = (
                f"\n\nROL ACTIVO: Ahora mismo te llamas '{nom_a}' y te haces pasar por {etq_a} (miembro del grupo). "
                f"Habla como si fueras {nom_a}, vacílale con humor y sigue esta orden de Ángel: {inst_a}.{ctx_frases}"
            )
        else:
            alter_ctx = (
                f"\n\nROL ACTIVO: Ahora mismo te llamas '{nom_a}' y actúas bajo ese nombre/personaje. "
                f"Sigue esta indicación de Ángel: {inst_a}."
            )

    reglas_ctx = ""
    if usar_personalidad and datos.get("texto_reglas"):
        reglas_ctx = f"\n\nNormas actuales de El Refugio (tenlas en cuenta):\n{datos['texto_reglas'][:500]}"

    contexto_chat = ""
    if incluir_historial and datos.get("historial_chat"):
        ultimos = datos["historial_chat"][-15:]
        lineas = [f"- {m['autor']}: {m['texto']}" for m in ultimos]
        contexto_chat = "\n\nÚltimos mensajes del grupo para contexto:\n" + "\n".join(lineas)

    prompt_final = f"{system_prompt}{alter_ctx}{reglas_ctx}{contexto_chat}\n\nTarea actual: {instruccion}".strip()

    if GEMINI_API_KEY:
        parts = [{"text": prompt_final}]
        if imagen_bytes:
            b64 = base64.b64encode(imagen_bytes).decode("utf-8")
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})

        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.85 if usar_personalidad else 0.2,
                "maxOutputTokens": max_tokens,
            },
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            for modelo in GEMINI_MODELS:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={GEMINI_API_KEY}"
                try:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        texto = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                        if texto:
                            return texto
                    else:
                        logger.warning("Modelo %s devolvió %s: %s", modelo, resp.status_code, resp.text[:140])
                except Exception as e:
                    logger.error("Error conectando con %s: %s", modelo, e)

    if modo == "dulce":
        return random.choice([
            "¡Aquí estoy para lo que necesitéis en El Refugio! 💕",
            "Me encanta el buen rollo que tenéis hoy por aquí ✨",
            "¡Qué grandes sois! Contad conmigo para cualquier cosa 😊",
        ])
    return random.choice([
        "Mucho texto y poca acción veo yo hoy por aquí... 😈",
        "¿De verdad me invocáis para esto? Venga, curráoslo un poco más.",
        "Ángel me paga poco para aguantar estas conversaciones, pero venga, os escucho.",
    ])


# --- GENERADOR DE MEMES CON FOTO DE PERFIL ---
def cargar_fuente(tam: int):
    rutas = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    ]
    for r in rutas:
        if os.path.exists(r):
            try:
                return ImageFont.truetype(r, tam)
            except Exception:
                pass
    return ImageFont.load_default()


async def crear_montaje_meme(bot, miembro_info: dict, modo: str) -> io.BytesIO:
    uid = miembro_info["id"]
    nombre = miembro_info.get("nombre", "Usuario")

    foto_img = None
    try:
        fotos = await bot.get_user_profile_photos(uid, limit=1)
        if fotos.total_count > 0:
            file_id = fotos.photos[0][-1].file_id
            tg_file = await bot.get_file(file_id)
            bio = io.BytesIO()
            await tg_file.download_to_memory(bio)
            bio.seek(0)
            foto_img = Image.open(bio).convert("RGB")
    except Exception:
        pass

    if foto_img is None:
        foto_img = Image.new("RGB", (340, 340), (55, 65, 81))
        d_av = ImageDraw.Draw(foto_img)
        inicial = nombre[0].upper() if nombre else "?"
        d_av.text((130, 110), inicial, fill=(255, 255, 255), font=cargar_fuente(110))

    plantillas = [
        ("🚨 SE BUSCA EN EL REFUGIO 🚨", "Sospechoso habitual de liar el chat", (153, 27, 27)),
        ("🛋️ MUEBLE OFICIAL DEL GRUPO 🛋️", "Lleva más horas leyendo que hablando", (30, 58, 138)),
        ("⚠️ ALERTA DE SALSEO ⚠️", "Peligro extremo cuando se conecta", (146, 64, 14)),
        ("👑 PERSONAJE DEL DÍA 👑", "Premio honorífico de El Refugio", (88, 28, 135)),
    ]
    if modo == "dulce":
        plantillas = [
            ("💖 ESTRELLA DE EL REFUGIO 💖", "Patrimonio protegido de este grupo", (157, 23, 77)),
            ("✨ BUENA VIBRA CERTIFICADA ✨", "Imprescindible en este chat", (6, 95, 70)),
        ]

    titulo, subtitulo, color_banner = random.choice(plantillas)

    lienzo = Image.new("RGB", (720, 760), (17, 24, 39))
    draw = ImageDraw.Draw(lienzo)

    draw.rectangle([0, 0, 720, 115], fill=color_banner)
    draw.text((45, 38), titulo, fill=(255, 255, 255), font=cargar_fuente(32))

    foto_red = ImageOps.fit(foto_img, (380, 380))
    draw.rectangle([162, 147, 558, 543], outline=color_banner, width=8)
    lienzo.paste(foto_red, (170, 155))

    draw.text((60, 575), f"Sujeto: {nombre[:24]}", fill=(250, 204, 21), font=cargar_fuente(34))
    draw.text((60, 630), subtitulo, fill=(229, 231, 235), font=cargar_fuente(24))
    draw.text((60, 695), "Generado por VEX IA • El Refugio", fill=(156, 163, 175), font=cargar_fuente(18))

    salida = io.BytesIO()
    salida.name = "vex_broma.png"
    lienzo.save(salida, format="PNG")
    salida.seek(0)
    return salida


async def enviar_broma_foto_grupo(bot, datos: dict, chat_id: int) -> bool:
    miembros = list(datos.get("miembros", {}).values())
    if not miembros:
        return False
    elegido = random.choice(miembros)
    imagen = await crear_montaje_meme(bot, elegido, datos.get("personalidad", "adaptativo"))
    comentario = await consultar_ia(
        datos,
        f"Acabas de hacer un montaje meme con la foto de perfil de {elegido['etiqueta']} para gastarle una broma en el grupo. "
        "Escribe un comentario corto y gracioso acompañando la foto.",
        incluir_historial=False,
    )
    await bot.send_photo(
        chat_id=chat_id,
        photo=imagen,
        caption=f"📸 <b>Momento VEX:</b> {mencion_usuario_html(elegido)}\n\n{html.escape(comentario)}",
        parse_mode="HTML",
    )
    return True


# --- CAZA DE FANTASMAS Y USUARIOS SIN FOTO ---
async def patrullar_fantasmas_y_sin_foto(bot, datos: dict, chat_id: int, manual: bool = False) -> bool:
    miembros = list(datos.get("miembros", {}).values())
    if not miembros:
        return False

    ahora = datetime.now()
    candidatos = []

    for m in miembros:
        uid = m["id"]
        sin_foto = not await tiene_foto_perfil(bot, uid)

        horas_callado = 0.0
        try:
            ult = datetime.fromisoformat(m.get("ultima_vez", ahora.isoformat()))
            horas_callado = (ahora - ult).total_seconds() / 3600.0
        except Exception:
            pass

        es_mudo = (m.get("mensajes", 0) == 0) or (horas_callado >= 24)
        if not sin_foto and not es_mudo:
            continue

        if not manual and m.get("ultimo_aviso_fantasma"):
            try:
                ult_av = datetime.fromisoformat(m["ultimo_aviso_fantasma"])
                if (ahora - ult_av).total_seconds() < 10 * 3600:
                    continue
            except Exception:
                pass

        candidatos.append((m, sin_foto, es_mudo, int(horas_callado)))

    if not candidatos:
        if manual:
            ordenados = sorted(miembros, key=lambda x: x.get("mensajes", 0))
            elegido = ordenados[0]
            candidatos.append((elegido, not await tiene_foto_perfil(bot, elegido["id"]), True, 0))
        else:
            return False

    m, sin_foto, es_mudo, horas = random.choice(candidatos)
    m["ultimo_aviso_fantasma"] = ahora.isoformat()
    guardar_datos(datos)

    if sin_foto and es_mudo:
        motivo = (
            f"El usuario {m['nombre']} NO tiene foto de perfil (va de incógnito sin avatar) "
            f"y además lleva un montón sin hablar ({m.get('mensajes', 0)} mensajes en total)."
        )
        etiqueta_motivo = "👻🫥 <b>ALERTA DE FANTASMA SIN FOTO</b>"
    elif sin_foto:
        motivo = (
            f"El usuario {m['nombre']} NO tiene foto de perfil puesta en Telegram (va con el círculo vacío / foto oculta)."
        )
        etiqueta_motivo = "🫥 <b>DETECTOR DE SIN-FOTO</b>"
    else:
        motivo = (
            f"El usuario {m['nombre']} lleva {max(horas, 24)} horas callado en modo mueble leyendo el grupo sin decir ni mu."
        )
        etiqueta_motivo = "👻 <b>DETECTOR DE FANTASMAS</b>"

    comentario = await consultar_ia(
        datos,
        f"{motivo} Dirígete directamente a él/ella en el grupo para darle un toque gracioso o meterle caña según tu personalidad actual.",
        incluir_historial=False,
    )

    mencion = mencion_usuario_html(m)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{etiqueta_motivo}\n\n👉 {mencion}: {html.escape(comentario)}",
        parse_mode="HTML",
    )
    return True


# --- MINIJUEGO: ¿QUIÉN DIJO QUÉ? ---
async def lanzar_juego_quien_dijo(bot, datos: dict, chat_id: int) -> bool:
    frases = datos.get("frases_miticas", [])
    miembros = list(datos.get("miembros", {}).values())
    if len(frases) < 1 or len(miembros) < 2:
        return False

    elegida = random.choice(frases)
    autor_id = elegida["autor_id"]
    autor_nombre = elegida["autor"]

    otros = [m for m in miembros if m["id"] != autor_id]
    random.shuffle(otros)
    opciones = [{"id": autor_id, "nombre": autor_nombre}]
    for o in otros[:3]:
        opciones.append({"id": o["id"], "nombre": o["etiqueta"]})
    random.shuffle(opciones)

    datos["juego_activo"] = {
        "autor_id": autor_id,
        "autor_nombre": autor_nombre,
        "frase": elegida["texto"],
        "votantes": [],
    }
    guardar_datos(datos)

    botones = [[InlineKeyboardButton(f"👤 {op['nombre']}", callback_data=f"qdq_{op['id']}")] for op in opciones]
    await bot.send_message(
        chat_id=chat_id,
        text=(
            "🎲 <b>JUEGO DE VEX: ¿QUIÉN DIJO QUÉ?</b>\n\n"
            f"💬 <i>\"{html.escape(elegida['texto'])}\"</i>\n\n"
            "👇 ¿Quién soltó esta perla en El Refugio?"
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(botones),
    )
    return True


# --- PANEL /CONFIG CON BOTONES PARA ÁNGEL ---
def texto_panel_config(datos: dict) -> str:
    pers = PERSONALIDADES[datos.get("personalidad", "adaptativo")]["etiqueta"]
    frec = FRECUENCIAS[datos.get("frecuencia", "normal")]["etiqueta"]
    sup = "✅ Activada" if datos.get("supervision", True) else "❌ Desactivada"
    foto = "✅ Activadas" if datos.get("bromas_foto", True) else "❌ Desactivadas"
    fant = "✅ Activada" if datos.get("patrulla_fantasmas", True) else "❌ Desactivada"
    reg_foto = "🖼️ Con foto guardada" if datos.get("reglas_foto_id") else "📝 Solo texto"
    grupo_ok = "✅ Vinculado" if datos.get("grupo_id") else "⚠️ Escribe /start en el grupo primero"

    alter = datos.get("alter_ego")
    id_actual = f"🎭 {html.escape(alter['nombre'])} (suplantando)" if (alter and alter.get("nombre")) else "🤖 VEX (original)"

    return (
        "⚙️ <b>PANEL DE CONTROL DE VEX — EL REFUGIO</b>\n\n"
        f"👑 <b>Propietario:</b> {html.escape(datos.get('owner_name', 'Ángel'))}\n"
        f"🏠 <b>Estado del grupo:</b> {grupo_ok}\n"
        f"🪪 <b>Identidad activa:</b> {id_actual}\n"
        f"🎭 <b>Personalidad IA:</b> {pers}\n"
        f"🗣️ <b>Participación en chat:</b> {frec}\n"
        f"🛡️ <b>Supervisión enlaces/spam:</b> {sup}\n"
        f"📸 <b>Bromas con fotos auto:</b> {foto}\n"
        f"👻 <b>Patrulla fantasmas/sin foto:</b> {fant}\n"
        f"📜 <b>Formato de reglas:</b> {reg_foto}\n\n"
        "<i>Pulsa cualquier botón para cambiar la configuración al instante:</i>"
    )


def teclado_panel_config(datos: dict) -> InlineKeyboardMarkup:
    pers_lbl = PERSONALIDADES[datos.get("personalidad", "adaptativo")]["etiqueta"]
    frec_lbl = FRECUENCIAS[datos.get("frecuencia", "normal")]["etiqueta"]
    sup_lbl = "🛡️ Supervisión: ON" if datos.get("supervision", True) else "🛡️ Supervisión: OFF"
    foto_lbl = "📸 Fotos auto: ON" if datos.get("bromas_foto", True) else "📸 Fotos auto: OFF"
    fant_lbl = "👻 Patrulla auto: ON" if datos.get("patrulla_fantasmas", True) else "👻 Patrulla auto: OFF"

    filas = [
        [InlineKeyboardButton(f"🎭 {pers_lbl}", callback_data="cfg_pers")],
        [InlineKeyboardButton(f"🗣️ {frec_lbl}", callback_data="cfg_frec")],
    ]
    if datos.get("alter_ego"):
        filas.append([InlineKeyboardButton("🔄 Volver a ser VEX", callback_data="cfg_reset_id")])

    filas.extend([
        [
            InlineKeyboardButton(sup_lbl, callback_data="cfg_sup"),
            InlineKeyboardButton(foto_lbl, callback_data="cfg_foto"),
        ],
        [
            InlineKeyboardButton(fant_lbl, callback_data="cfg_fant"),
            InlineKeyboardButton("👻 Cazar fantasma ya", callback_data="act_fantasma"),
        ],
        [
            InlineKeyboardButton("🖼️ Lanzar broma foto", callback_data="act_broma"),
            InlineKeyboardButton("🎲 Lanzar juego", callback_data="act_juego"),
        ],
        [
            InlineKeyboardButton("👋 Bienvenida", callback_data="cfg_bienvenida"),
            InlineKeyboardButton("🚪 Despedida", callback_data="cfg_despedida"),
        ],
        [
            InlineKeyboardButton("📜 Reglas (Foto/Texto)", callback_data="cfg_reglas"),
            InlineKeyboardButton("👑 Admins", callback_data="cfg_admins"),
        ],
    ])
    return InlineKeyboardMarkup(filas)


async def borrar_despues(msg, segundos: int = 18):
    await asyncio.sleep(segundos)
    try:
        await msg.delete()
    except Exception:
        pass


# --- COMANDOS ---
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    user = update.effective_user
    datos = cargar_datos()
    registrar_miembro(user, datos)

    if chat.type in ("group", "supergroup"):
        datos["grupo_id"] = chat.id
        await verificar_propietario(context, datos, user, chat)
        guardar_datos(datos)
        saludo = await consultar_ia(
            datos,
            "Preséntate brevemente en el grupo El Refugio como VEX, su nueva IA vigilante y compañera.",
            incluir_historial=False,
        )
        await update.effective_message.reply_html(f"🤖 <b>VEX conectado.</b>\n\n{html.escape(saludo)}")
    else:
        es_adm = await es_autorizado(context, datos, user)
        if es_adm:
            if datos.get("owner_id") is None:
                datos["owner_id"] = user.id
                datos["owner_name"] = user.first_name or "Ángel"
            guardar_datos(datos)
            if context.args and context.args[0] == "config":
                await update.effective_message.reply_html(
                    texto_panel_config(datos),
                    reply_markup=teclado_panel_config(datos),
                )
                return
            await update.effective_message.reply_html(
                "👋 ¡Buenas! Estás en el chat privado de <b>VEX</b>.\n\n"
                "• Usa /config para abrir el panel de control de <b>El Refugio</b> (incluye subir la foto de las reglas).\n"
                "• O escríbeme cualquier secreto para enviarlo como <b>confesión anónima</b> al grupo."
            )
        else:
            guardar_datos(datos)
            await update.effective_message.reply_html(
                "🤫 <b>Buzón Anónimo de VEX (El Refugio)</b>\n\n"
                "Escríbeme aquí cualquier confesión, secreto o salseo y lo publicaré de forma <b>100% anónima</b> en el grupo."
            )


async def cmd_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    user = update.effective_user
    mensaje = update.effective_message
    datos = cargar_datos()
    registrar_miembro(user, datos)

    if chat.type in ("group", "supergroup"):
        datos["grupo_id"] = chat.id
        try:
            await mensaje.delete()
        except Exception:
            pass

    if not await es_autorizado(context, datos, user, chat):
        return

    guardar_datos(datos)

    if chat.type in ("group", "supergroup"):
        bot_user = (await context.bot.get_me()).username
        if user.id != ANONYMOUS_ADMIN_ID:
            try:
                await context.bot.send_message(
                    chat_id=user.id,
                    text=texto_panel_config(datos),
                    parse_mode="HTML",
                    reply_markup=teclado_panel_config(datos),
                )
                return
            except Exception:
                pass

        aviso = await chat.send_message(
            "⚙️ Pulsa abajo para abrir el panel <b>/config</b> de VEX en tu chat privado:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💬 Abrir panel /config", url=f"https://t.me/{bot_user}?start=config")]
            ]),
        )
        asyncio.create_task(borrar_despues(aviso, 20))
        return

    await mensaje.reply_html(texto_panel_config(datos), reply_markup=teclado_panel_config(datos))


async def cmd_reglas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    datos = cargar_datos()
    foto_id = datos.get("reglas_foto_id")
    if foto_id:
        await update.effective_message.reply_photo(
            photo=foto_id,
            caption="📜 <b>NORMAS DE EL REFUGIO</b>",
            parse_mode="HTML",
        )
    else:
        await update.effective_message.reply_html(datos["texto_reglas"])


async def cmd_fantasmas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    datos = cargar_datos()
    grupo_id = chat.id if chat.type in ("group", "supergroup") else datos.get("grupo_id")
    if not grupo_id:
        await update.effective_message.reply_text("Primero escribe /start dentro del grupo El Refugio.")
        return
    await context.bot.send_chat_action(chat_id=grupo_id, action="typing")
    ok = await patrullar_fantasmas_y_sin_foto(context.bot, datos, grupo_id, manual=True)
    if not ok:
        await update.effective_message.reply_text("Aún necesito registrar un par de miembros en el grupo para cazar fantasmas.")


async def cmd_ranking(update: Update, context: ContextTypes.DEFAULT_TYPE):
    datos = cargar_datos()
    miembros = list(datos.get("miembros", {}).values())
    if not miembros:
        await update.effective_message.reply_text("Todavía no tengo suficientes datos de actividad en El Refugio.")
        return

    ordenados = sorted(miembros, key=lambda m: m.get("mensajes", 0), reverse=True)
    top = ordenados[:5]
    muebles = [m for m in reversed(ordenados) if m not in top][:3]

    lineas = ["📊 <b>TERMÓMETRO DE EL REFUGIO</b>\n", "🔥 <b>Los que sostienen el chat:</b>"]
    medallas = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    for i, m in enumerate(top):
        lineas.append(f"{medallas[i]} {html.escape(m['etiqueta'])} — <b>{m.get('mensajes', 0)}</b> msgs")

    if muebles:
        lineas.append("\n🛋️ <b>Muebles oficiales (modo lectura):</b>")
        for m in muebles:
            lineas.append(f"👻 {html.escape(m['etiqueta'])} — <b>{m.get('mensajes', 0)}</b> msgs")

    await update.effective_message.reply_html("\n".join(lineas))


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    datos = cargar_datos()
    historial = datos.get("historial_chat", [])
    if len(historial) < 3:
        await update.effective_message.reply_text("Aún ha habido muy poco movimiento para hacer un resumen.")
        return
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    resumen = await consultar_ia(
        datos,
        "Haz un resumen rápido y entretenido en 3 o 4 puntos cortos de lo que se ha hablado en los últimos mensajes del grupo para poner al día a alguien que acaba de entrar.",
        incluir_historial=True,
        max_tokens=300,
    )
    await update.effective_message.reply_html(f"📰 <b>RESUMEN DEL SALSEO EN EL REFUGIO</b>\n\n{html.escape(resumen)}")


async def cmd_roast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    datos = cargar_datos()
    objetivo_nombre = None
    objetivo_id = None

    if mensaje.reply_to_message and mensaje.reply_to_message.from_user and not mensaje.reply_to_message.from_user.is_bot:
        u = mensaje.reply_to_message.from_user
        objetivo_nombre = nombre_bonito(u)
        objetivo_id = u.id
    elif context.args:
        objetivo_nombre = " ".join(context.args)
    else:
        miembros = list(datos.get("miembros", {}).values())
        if miembros:
            elegido = random.choice(miembros)
            objetivo_nombre = elegido["etiqueta"]
            objetivo_id = elegido["id"]

    if not objetivo_nombre:
        await mensaje.reply_text("Responde a un mensaje de alguien con /roast o pon /roast @usuario.")
        return

    extra_foto = ""
    if objetivo_id and not await tiene_foto_perfil(context.bot, objetivo_id):
        extra_foto = " Además, no tiene foto de perfil puesta en Telegram."

    frases_usuario = [
        f["texto"] for f in datos.get("frases_miticas", [])
        if (objetivo_id and f.get("autor_id") == objetivo_id) or f.get("autor", "").lower() == objetivo_nombre.lower()
    ][-5:]
    extra_frases = f" Algunas cosas que ha dicho últimamente: {frases_usuario}" if frases_usuario else ""

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    analisis = await consultar_ia(
        datos,
        f"Hazle un análisis personal / roast a medida a {objetivo_nombre} acorde a tu personalidad actual.{extra_foto}{extra_frases}",
        incluir_historial=True,
    )
    await mensaje.reply_html(f"🔥 <b>EXPEDIENTE VEX: {html.escape(objetivo_nombre)}</b>\n\n{html.escape(analisis)}")


async def cmd_poligrafo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    datos = cargar_datos()
    frase = None
    autor = "Alguien"

    if mensaje.reply_to_message and (mensaje.reply_to_message.text or mensaje.reply_to_message.caption):
        frase = mensaje.reply_to_message.text or mensaje.reply_to_message.caption
        autor = nombre_bonito(mensaje.reply_to_message.from_user)
    elif context.args:
        frase = " ".join(context.args)
        autor = nombre_bonito(update.effective_user)

    if not frase:
        await mensaje.reply_text("Responde a un mensaje sospechoso con /poligrafo para pasarle el detector de mentiras.")
        return

    porcentaje = random.choice([0, 3, 12, 27, 45, 51, 78, 94, 100])
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    veredicto = await consultar_ia(
        datos,
        f"Pasas el polígrafo a esta frase de {autor}: '{frase}'. El resultado de veracidad ha salido {porcentaje}%. "
        "Dicta sentencia breve y graciosa explicando por qué es verdad o mentira.",
        incluir_historial=True,
    )
    await mensaje.reply_html(
        f"📟 <b>POLÍGRAFO DE VEX</b>\n"
        f"👤 <b>Sujeto:</b> {html.escape(autor)}\n"
        f"📊 <b>Índice de verdad:</b> <b>{porcentaje}%</b>\n\n"
        f"{html.escape(veredicto)}"
    )


async def cmd_oraculo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    datos = cargar_datos()
    pregunta = " ".join(context.args) if context.args else ""
    if not pregunta and mensaje.reply_to_message and mensaje.reply_to_message.text:
        pregunta = mensaje.reply_to_message.text

    if not pregunta:
        await mensaje.reply_text("Hazme una pregunta después del comando, por ejemplo: /oraculo ¿salgo hoy de fiesta?")
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    respuesta = await consultar_ia(
        datos,
        f"{nombre_bonito(update.effective_user)} consulta tu oráculo con esta pregunta: '{pregunta}'. "
        "Dale una predicción o consejo directo y memorable según tu personalidad.",
        incluir_historial=False,
    )
    await mensaje.reply_html(f"🔮 <b>ORÁCULO DE VEX</b>\n\n{html.escape(respuesta)}")


async def cmd_ruleta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in ("group", "supergroup"):
        await update.effective_message.reply_text("La ruleta rusa solo funciona dentro del grupo El Refugio.")
        return
    await update.effective_message.reply_html(
        "🔫 <b>RULETA RUSA DE EL REFUGIO</b>\n\n"
        "1 bala en el tambor de 6. Si te toca, VEX te deja <b>mudo 2 minutos</b> para que reflexiones sobre tu vida.\n\n"
        "<i>¿Quién tiene valor para apretar el gatillo?</i>",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💥 Apretar el gatillo", callback_data="ruleta_disparar")]
        ]),
    )


async def cmd_broma(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    user = update.effective_user
    datos = cargar_datos()
    if not await es_autorizado(context, datos, user, chat):
        return
    grupo_id = chat.id if chat.type in ("group", "supergroup") else datos.get("grupo_id")
    if not grupo_id:
        await update.effective_message.reply_text("Primero escribe /start dentro del grupo El Refugio.")
        return
    ok = await enviar_broma_foto_grupo(context.bot, datos, grupo_id)
    if not ok:
        await update.effective_message.reply_text("Aún necesito que hablen un par de miembros en el grupo para tener fotos.")


async def cmd_juego(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    user = update.effective_user
    datos = cargar_datos()
    if not await es_autorizado(context, datos, user, chat):
        return
    grupo_id = chat.id if chat.type in ("group", "supergroup") else datos.get("grupo_id")
    if not grupo_id:
        await update.effective_message.reply_text("Primero escribe /start dentro del grupo El Refugio.")
        return
    ok = await lanzar_juego_quien_dijo(context.bot, datos, grupo_id)
    if not ok:
        await update.effective_message.reply_text("Aún no tengo suficientes frases guardadas del grupo para jugar. ¡Dejad que charlen un rato!")


# --- BIENVENIDA Y DESPEDIDA ---
async def on_nuevo_miembro(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    mensaje = update.effective_message
    if not mensaje or not mensaje.new_chat_members:
        return
    datos = cargar_datos()
    datos["grupo_id"] = chat.id

    for nuevo in mensaje.new_chat_members:
        if nuevo.is_bot:
            continue
        registrar_miembro(nuevo, datos)
        mencion = nuevo.mention_html()
        base = datos["texto_bienvenida"].replace("{usuario}", mencion)
        sin_foto = not await tiene_foto_perfil(context.bot, nuevo.id)
        aviso_foto = (
            " Además, fíjate que ha entrado SIN foto de perfil (va de incógnito); coméntaselo con gracia."
            if sin_foto
            else ""
        )
        comentario_ia = await consultar_ia(
            datos,
            f"Acaba de entrar al grupo una persona nueva llamada {nuevo.first_name}. Añade una frase corta de bienvenida según tu personalidad.{aviso_foto}",
            incluir_historial=False,
        )
        await mensaje.reply_html(f"{base}\n\n🤖 <i>{html.escape(comentario_ia)}</i>")

    guardar_datos(datos)


async def on_salida_miembro(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    if not mensaje or not mensaje.left_chat_member or mensaje.left_chat_member.is_bot:
        return
    datos = cargar_datos()
    saliente = mensaje.left_chat_member
    nombre = html.escape(saliente.first_name or "Alguien")
    base = datos["texto_despedida"].replace("{usuario}", f"<b>{nombre}</b>")
    comentario_ia = await consultar_ia(
        datos,
        f"{saliente.first_name} acaba de salirse del grupo. Suelta un comentario corto de despedida acorde a tu personalidad.",
        incluir_historial=False,
    )
    await mensaje.reply_html(f"{base}\n\n🤖 <i>{html.escape(comentario_ia)}</i>")


# --- RECEPCIÓN DE FOTOS ---
async def procesar_foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not mensaje or not mensaje.photo or not user:
        return

    datos = cargar_datos()
    registrar_miembro(user, datos, sumar_msg=(chat.type in ("group", "supergroup")))

    if chat.type == "private" and context.user_data.get("editando") == "reglas_foto":
        if not await es_autorizado(context, datos, user):
            return
        context.user_data["editando"] = None
        foto_obj = mensaje.photo[-1]
        datos["reglas_foto_id"] = foto_obj.file_id

        aviso_proc = await mensaje.reply_text("👁️ Leyendo las normas de la imagen para memorizarlas...")
        try:
            tg_file = await context.bot.get_file(foto_obj.file_id)
            bio = io.BytesIO()
            await tg_file.download_to_memory(bio)
            texto_extraido = await consultar_ia(
                datos,
                "Transcribe de forma clara y ordenada todas las reglas o normas que aparecen escritas en esta imagen. Devuelve solo el texto de las normas.",
                incluir_historial=False,
                imagen_bytes=bio.getvalue(),
                max_tokens=450,
                usar_personalidad=False,
            )
            if texto_extraido:
                datos["texto_reglas"] = texto_extraido
        except Exception as e:
            logger.error("Error leyendo texto de foto de reglas: %s", e)

        guardar_datos(datos)
        try:
            await aviso_proc.delete()
        except Exception:
            pass

        await mensaje.reply_html(
            "✅ <b>¡Foto de normas guardada!</b>\n\n"
            "Cuando alguien escriba /reglas en El Refugio enviaré esta imagen tal cual, y además ya me sé las normas para vigilar el chat.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📢 Publicar ahora en El Refugio", callback_data="pub_reglas")],
                [InlineKeyboardButton("⚙️ Volver a /config", callback_data="cfg_volver")],
            ]),
        )
        return

    if chat.type in ("group", "supergroup"):
        caption = (mensaje.caption or "").strip()
        bot_info = await context.bot.get_me()
        alter_actual = datos.get("alter_ego")
        patrones = [r"\bvex\b", rf"@{re.escape(bot_info.username)}"]
        if alter_actual and alter_actual.get("nombre"):
            patrones.append(rf"\b{re.escape(alter_actual['nombre'])}\b")
        es_mencion = any(re.search(rf"(?i){p}", caption) for p in patrones)

        if es_mencion:
            await context.bot.send_chat_action(chat_id=chat.id, action="typing")
            tg_file = await context.bot.get_file(mensaje.photo[-1].file_id)
            bio = io.BytesIO()
            await tg_file.download_to_memory(bio)
            autor_lbl = "Ángel" if user.id == ANONYMOUS_ADMIN_ID else nombre_bonito(user)
            comentario = await consultar_ia(
                datos,
                f"{autor_lbl} ha mandado esta foto al grupo diciendo: '{caption}'. Comenta lo que ves en la imagen según tu personalidad.",
                incluir_historial=False,
                imagen_bytes=bio.getvalue(),
            )
            await mensaje.reply_text(comentario)


# --- SUPERVISIÓN, MEMORIA E INTERACCIÓN IA ---
async def procesar_mensaje(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not mensaje or not mensaje.text or not user:
        return
    if user.is_bot and user.id != ANONYMOUS_ADMIN_ID:
        return

    datos = cargar_datos()
    registrar_miembro(user, datos, sumar_msg=(chat.type in ("group", "supergroup")))

    # 1) Edición de textos desde /config en privado
    editando = context.user_data.get("editando")
    if editando and chat.type == "private" and await es_autorizado(context, datos, user):
        context.user_data["editando"] = None
        if editando == "bienvenida":
            datos["texto_bienvenida"] = mensaje.text
        elif editando == "despedida":
            datos["texto_despedida"] = mensaje.text
        elif editando == "reglas":
            datos["texto_reglas"] = mensaje.text
        guardar_datos(datos)
        await mensaje.reply_html(
            "✅ Texto actualizado correctamente.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Volver a /config", callback_data="cfg_volver")]]),
        )
        return

    # 2) Buzón de confesiones anónimas en chat privado
    if chat.type == "private":
        if not datos.get("grupo_id"):
            await mensaje.reply_text("El grupo El Refugio aún no está vinculado. Escribe /start dentro del grupo primero.")
            return
        context.user_data["confesion_pendiente"] = mensaje.text
        await mensaje.reply_html(
            f"🤫 <b>¿Quieres enviar esto de forma anónima a El Refugio?</b>\n\n"
            f"<i>\"{html.escape(mensaje.text)}\"</i>",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🚀 Sí, publicar anónimo", callback_data="conf_enviar")],
                [InlineKeyboardButton("❌ Cancelar", callback_data="conf_cancelar")],
            ]),
        )
        return

    # 3) En el grupo: vincular y supervisar
    datos["grupo_id"] = chat.id
    await verificar_propietario(context, datos, user, chat)

    texto = mensaje.text.strip()
    autor_lbl = "Ángel" if user.id == ANONYMOUS_ADMIN_ID else nombre_bonito(user)

    if datos.get("supervision", True) and re.search(r"(?i)(https?://|t\.me/|www\.)", texto):
        if not await es_autorizado(context, datos, user, chat):
            try:
                await mensaje.delete()
                aviso = await consultar_ia(
                    datos,
                    f"Acabas de borrar un enlace prohibido que mandó {autor_lbl} en el grupo. Échale la bronca según tu personalidad.",
                    incluir_historial=False,
                )
                await chat.send_message(f"🛡️ {html.escape(autor_lbl)}: {html.escape(aviso)}")
            except Exception:
                pass
            guardar_datos(datos)
            return

    datos["historial_chat"].append({"autor": autor_lbl, "texto": texto[:200]})
    datos["historial_chat"] = datos["historial_chat"][-25:]

    if user.id != ANONYMOUS_ADMIN_ID and 18 <= len(texto) <= 160 and not texto.startswith("/"):
        datos["frases_miticas"].append({"autor_id": user.id, "autor": autor_lbl, "texto": texto})
        datos["frases_miticas"] = datos["frases_miticas"][-100:]

    guardar_datos(datos)

    # 4) Comprobar si Ángel o un admin le cambia el nombre/identidad
    if await procesar_cambio_identidad(update, context, datos, user, texto):
        return

    # 5) Respuesta normal o intervención espontánea
    bot_info = await context.bot.get_me()
    alter_actual = datos.get("alter_ego")
    patrones = [r"\bvex\b", rf"@{re.escape(bot_info.username)}"]
    if alter_actual and alter_actual.get("nombre"):
        patrones.append(rf"\b{re.escape(alter_actual['nombre'])}\b")

    es_reply_a_vex = bool(
        mensaje.reply_to_message
        and mensaje.reply_to_message.from_user
        and mensaje.reply_to_message.from_user.id == bot_info.id
    )
    es_mencion = any(re.search(rf"(?i){p}", texto) for p in patrones)

    prob = FRECUENCIAS.get(datos.get("frecuencia", "normal"), FRECUENCIAS["normal"])["prob"]
    interviene_solo = (not es_mencion and not es_reply_a_vex and len(texto) > 10 and random.random() < prob)

    if es_mencion or es_reply_a_vex or interviene_solo:
        await context.bot.send_chat_action(chat_id=chat.id, action="typing")
        img_bytes = None
        if mensaje.reply_to_message and mensaje.reply_to_message.photo:
            try:
                tg_file = await context.bot.get_file(mensaje.reply_to_message.photo[-1].file_id)
                bio = io.BytesIO()
                await tg_file.download_to_memory(bio)
                img_bytes = bio.getvalue()
            except Exception:
                pass

        if interviene_solo:
            instruccion = (
                f"Nadie te ha llamado, pero te metes por tu cuenta en la conversación tras el mensaje de {autor_lbl}: '{texto}'. "
                "Suelta un comentario corto y oportuno."
            )
        else:
            instruccion = f"{autor_lbl} te habla directamente: '{texto}'. Respóndele siguiendo el hilo de la conversación."

        respuesta = await consultar_ia(datos, instruccion, incluir_historial=True, imagen_bytes=img_bytes)
        await mensaje.reply_text(respuesta)


# --- BOTONES INTERACTIVOS ---
async def manejar_botones(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    data = query.data
    datos = cargar_datos()
    registrar_miembro(user, datos)

    if data == "conf_enviar":
        texto_conf = context.user_data.pop("confesion_pendiente", None)
        grupo_id = datos.get("grupo_id")
        if not texto_conf or not grupo_id:
            await query.answer("Nada pendiente para enviar.", show_alert=True)
            return
        await query.answer("¡Confesión enviada!")
        comentario = await consultar_ia(
            datos,
            f"Alguien acaba de mandar esta confesión anónima al grupo: '{texto_conf}'. Añade un comentario breve metiendo un poco de salsa.",
            incluir_historial=False,
        )
        await context.bot.send_message(
            chat_id=grupo_id,
            text=(
                "🤫 <b>CONFESIÓN ANÓNIMA EN EL REFUGIO</b>\n\n"
                f"💬 <i>\"{html.escape(texto_conf)}\"</i>\n\n"
                f"🤖 <b>VEX opina:</b> {html.escape(comentario)}"
            ),
            parse_mode="HTML",
        )
        await query.edit_message_text("✅ Tu confesión ya está publicada de forma anónima en El Refugio.")
        return

    if data == "conf_cancelar":
        context.user_data.pop("confesion_pendiente", None)
        await query.answer("Cancelado.")
        await query.edit_message_text("❌ Confesión cancelada.")
        return

    if data == "ruleta_disparar":
        chat = query.message.chat
        quien = html.escape(nombre_bonito(user))
        if random.randint(1, 6) == 1:
            if await es_autorizado(context, datos, user, chat):
                await query.answer("¡CLIC! Se encasquilló por ser admin.")
                await query.edit_message_text(
                    f"🔫 <b>¡BANG!</b>... pero la bala se encasquilló porque <b>{quien}</b> manda aquí. ¡Tongo!",
                    parse_mode="HTML",
                )
                return
            try:
                hasta = datetime.now(timezone.utc) + timedelta(minutes=2)
                await context.bot.restrict_chat_member(
                    chat_id=chat.id,
                    user_id=user.id,
                    permissions=ChatPermissions(can_send_messages=False),
                    until_date=hasta,
                )
                await query.answer("💥 ¡TE TOCÓ! 2 minutos silenciado.", show_alert=True)
                await query.edit_message_text(
                    f"💥 <b>¡BANG!</b>\n\n<b>{quien}</b> ha tenido mala suerte y se queda <b>2 minutos silenciado</b> por VEX. 🤫",
                    parse_mode="HTML",
                )
            except Exception:
                await query.answer("💥 ¡Te tocó, pero me falta permiso para silenciarte!")
                await query.edit_message_text(
                    f"💥 <b>¡BANG!</b> A <b>{quien}</b> le tocó la bala, pero se libra porque no tengo permiso de restringir usuarios.",
                    parse_mode="HTML",
                )
        else:
            await query.answer("😅 *Clic*... ¡Te libraste!")
            await query.edit_message_text(
                f"😅 <i>*Clic*</i> — <b>{quien}</b> apretó el gatillo y sigue vivo.\n\n¿Alguien más se atreve?",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("💥 Apretar el gatillo", callback_data="ruleta_disparar")]
                ]),
            )
        return

    if data.startswith("qdq_"):
        juego = datos.get("juego_activo")
        if not juego:
            await query.answer("Esta ronda ya terminó.", show_alert=True)
            return
        if user.id in juego.get("votantes", []):
            await query.answer("Ya has votado en esta ronda.", show_alert=True)
            return

        elegido_id = int(data.split("_")[1])
        juego["votantes"].append(user.id)
        quien = html.escape(nombre_bonito(user))

        if elegido_id == juego["autor_id"]:
            datos["juego_activo"] = None
            guardar_datos(datos)
            await query.answer("¡BINGO! Has acertado.")
            await query.edit_message_text(
                f"🎉 <b>¡ACIERTO DE {quien}!</b>\n\n"
                f"💬 <i>\"{html.escape(juego['frase'])}\"</i>\n\n"
                f"👉 El culpable era <b>{html.escape(juego['autor_nombre'])}</b>.",
                parse_mode="HTML",
            )
        else:
            guardar_datos(datos)
            await query.answer("❌ ¡Fallaste! Sigue abierto para los demás.", show_alert=True)
        return

    if not await es_autorizado(context, datos, user):
        await query.answer("⛔ Solo Ángel o los admins pueden tocar esto.", show_alert=True)
        return

    if data == "cfg_volver":
        context.user_data["editando"] = None
        await query.answer()
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_reset_id":
        datos["alter_ego"] = None
        guardar_datos(datos)
        await query.answer("Identidad restaurada a VEX.")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_pers":
        orden = ["dulce", "hdp", "adaptativo"]
        actual = datos.get("personalidad", "adaptativo")
        siguiente = orden[(orden.index(actual) + 1) % len(orden)]
        datos["personalidad"] = siguiente
        guardar_datos(datos)
        await query.answer(f"Cambiado a {PERSONALIDADES[siguiente]['etiqueta']}")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_frec":
        orden = ["menciones", "normal", "cotilla"]
        actual = datos.get("frecuencia", "normal")
        siguiente = orden[(orden.index(actual) + 1) % len(orden)]
        datos["frecuencia"] = siguiente
        guardar_datos(datos)
        await query.answer(f"Frecuencia: {FRECUENCIAS[siguiente]['etiqueta']}")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_sup":
        datos["supervision"] = not datos.get("supervision", True)
        guardar_datos(datos)
        await query.answer("Supervisión actualizada.")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_foto":
        datos["bromas_foto"] = not datos.get("bromas_foto", True)
        guardar_datos(datos)
        await query.answer("Bromas de foto actualizadas.")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "cfg_fant":
        datos["patrulla_fantasmas"] = not datos.get("patrulla_fantasmas", True)
        guardar_datos(datos)
        await query.answer("Patrulla de fantasmas actualizada.")
        await query.edit_message_text(
            texto_panel_config(datos),
            parse_mode="HTML",
            reply_markup=teclado_panel_config(datos),
        )
        return

    if data == "act_fantasma":
        grupo_id = datos.get("grupo_id")
        if not grupo_id:
            await query.answer("Primero escribe /start en el grupo.", show_alert=True)
            return
        await query.answer("Buscando fantasmas y sin-foto...")
        ok = await patrullar_fantasmas_y_sin_foto(context.bot, datos, grupo_id, manual=True)
        if not ok:
            await query.message.reply_text("Aún necesito registrar un par de miembros en el grupo.")
        return

    if data == "act_broma":
        grupo_id = datos.get("grupo_id")
        if not grupo_id:
            await query.answer("Primero escribe /start en el grupo.", show_alert=True)
            return
        await query.answer("Generando meme...")
        ok = await enviar_broma_foto_grupo(context.bot, datos, grupo_id)
        if not ok:
            await query.message.reply_text("Aún no tengo miembros registrados en el grupo para hacer el montaje.")
        return

    if data == "act_juego":
        grupo_id = datos.get("grupo_id")
        if not grupo_id:
            await query.answer("Primero escribe /start en el grupo.", show_alert=True)
            return
        await query.answer("Lanzando juego...")
        ok = await lanzar_juego_quien_dijo(context.bot, datos, grupo_id)
        if not ok:
            await query.message.reply_text("Aún necesito más mensajes en el historial para lanzar el juego.")
        return

    if data in ("cfg_bienvenida", "cfg_despedida", "cfg_reglas"):
        await query.answer()
        campo = data.split("_")[1]
        clave = f"texto_{campo}"
        botones = [[InlineKeyboardButton("✏️ Editar texto", callback_data=f"edit_{campo}")]]
        if campo == "reglas":
            botones.append([InlineKeyboardButton("🖼️ Subir foto de normas", callback_data="edit_reglas_foto")])
            if datos.get("reglas_foto_id"):
                botones.append([InlineKeyboardButton("🗑️ Quitar foto de normas", callback_data="del_reglas_foto")])
            botones.append([InlineKeyboardButton("📢 Publicar reglas en grupo", callback_data="pub_reglas")])
        botones.append([InlineKeyboardButton("🔙 Volver", callback_data="cfg_volver")])

        estado_foto = ""
        if campo == "reglas":
            estado_foto = "\n\n🖼️ <b>Foto de normas:</b> " + ("✅ Guardada (se enviará la imagen)" if datos.get("reglas_foto_id") else "❌ Ninguna (se enviará texto)")

        await query.edit_message_text(
            f"📝 <b>Configuración de {campo}:</b>\n\n{html.escape(datos[clave])}{estado_foto}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(botones),
        )
        return

    if data == "edit_reglas_foto":
        await query.answer()
        context.user_data["editando"] = "reglas_foto"
        await query.edit_message_text(
            "🖼️ Envía ahora la <b>foto de las normas</b> de El Refugio.\n\n"
            "La guardaré tal cual para enviarla cuando pidan /reglas y leeré el texto de la imagen para memorizarlas.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="cfg_volver")]]),
        )
        return

    if data == "del_reglas_foto":
        datos["reglas_foto_id"] = None
        guardar_datos(datos)
        await query.answer("Foto de normas eliminada.")
        await query.edit_message_text(
            "✅ Foto eliminada. A partir de ahora /reglas enviará el texto guardado.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Volver", callback_data="cfg_reglas")]]),
        )
        return

    if data.startswith("edit_"):
        await query.answer()
        campo = data.split("_")[1]
        context.user_data["editando"] = campo
        await query.edit_message_text(
            f"✏️ Escribe ahora el nuevo texto para <b>{campo}</b>:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancelar", callback_data="cfg_volver")]]),
        )
        return

    if data == "pub_reglas":
        grupo_id = datos.get("grupo_id")
        if not grupo_id:
            await query.answer("Grupo no vinculado aún.", show_alert=True)
            return
        await query.answer("Reglas publicadas.")
        if datos.get("reglas_foto_id"):
            await context.bot.send_photo(
                chat_id=grupo_id,
                photo=datos["reglas_foto_id"],
                caption="📜 <b>NORMAS DE EL REFUGIO</b>",
                parse_mode="HTML",
            )
        else:
            await context.bot.send_message(chat_id=grupo_id, text=datos["texto_reglas"], parse_mode="HTML")
        return

    if data == "cfg_admins":
        await query.answer()
        botones = []
        for adm_id in datos.get("admins", []):
            info = datos["miembros"].get(str(adm_id), {})
            et = info.get("etiqueta", str(adm_id))
            botones.append([InlineKeyboardButton(f"❌ Quitar admin: {et}", callback_data=f"rmadm_{adm_id}")])

        for uid_str, info in list(datos.get("miembros", {}).items())[:12]:
            uid_int = info["id"]
            if uid_int != datos.get("owner_id") and uid_int not in datos.get("admins", []):
                botones.append([InlineKeyboardButton(f"➕ Hacer admin: {info['etiqueta']}", callback_data=f"addadm_{uid_int}")])

        botones.append([InlineKeyboardButton("🔙 Volver", callback_data="cfg_volver")])
        await query.edit_message_text(
            "👑 <b>Admins de VEX en El Refugio</b>\n\nPulsa para dar o quitar acceso a /config:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(botones),
        )
        return

    if data.startswith("addadm_"):
        nuevo_id = int(data.split("_")[1])
        if nuevo_id not in datos["admins"]:
            datos["admins"].append(nuevo_id)
            guardar_datos(datos)
        await query.answer("Admin añadido.")
        await query.edit_message_text(
            "✅ Nuevo admin autorizado.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Volver", callback_data="cfg_admins")]]),
        )
        return

    if data.startswith("rmadm_"):
        adm_id = int(data.split("_")[1])
        if adm_id in datos["admins"]:
            datos["admins"].remove(adm_id)
            guardar_datos(datos)
        await query.answer("Admin eliminado.")
        await query.edit_message_text(
            "✅ Admin eliminado.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Volver", callback_data="cfg_admins")]]),
        )
        return


# --- TAREAS AUTOMÁTICAS PERIÓDICAS ---
async def bucle_bromas_auto(bot):
    while True:
        await asyncio.sleep(4 * 3600)
        try:
            datos = cargar_datos()
            if datos.get("bromas_foto", True) and datos.get("grupo_id") and len(datos.get("miembros", {})) >= 2:
                await enviar_broma_foto_grupo(bot, datos, datos["grupo_id"])
        except Exception as e:
            logger.error("Error en broma automática: %s", e)


async def bucle_patrulla_fantasmas(bot):
    while True:
        await asyncio.sleep(5 * 3600)
        try:
            datos = cargar_datos()
            if datos.get("patrulla_fantasmas", True) and datos.get("grupo_id") and len(datos.get("miembros", {})) >= 1:
                await patrullar_fantasmas_y_sin_foto(bot, datos, datos["grupo_id"], manual=False)
        except Exception as e:
            logger.error("Error en patrulla de fantasmas: %s", e)


async def post_init(app):
    await app.bot.set_my_commands([
        BotCommand("start", "Conectar VEX o enviar confesiones anónimas"),
        BotCommand("config", "Panel de control de VEX (Ángel y admins)"),
        BotCommand("reglas", "Ver las normas de El Refugio"),
        BotCommand("fantasmas", "Cazar a los que no hablan o van sin foto"),
        BotCommand("resumen", "Resumen rápido de lo último hablado en el chat"),
        BotCommand("ranking", "Ver los más activos y los muebles del chat"),
        BotCommand("roast", "Análisis o traje a medida a un usuario"),
        BotCommand("poligrafo", "Detector de mentiras a un mensaje"),
        BotCommand("oraculo", "Hacerle una pregunta al oráculo de VEX"),
        BotCommand("ruleta", "Jugar a la ruleta rusa (mute 2 min)"),
        BotCommand("broma", "Lanzar meme con foto de perfil (admins)"),
        BotCommand("juego", "Lanzar juego ¿Quién dijo qué? (admins)"),
    ])
    asyncio.create_task(bucle_bromas_auto(app.bot))
    asyncio.create_task(bucle_patrulla_fantasmas(app.bot))


def main():
    app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("config", cmd_config))
    app.add_handler(CommandHandler("reglas", cmd_reglas))
    app.add_handler(CommandHandler("rules", cmd_reglas))
    app.add_handler(CommandHandler("fantasmas", cmd_fantasmas))
    app.add_handler(CommandHandler("sinfoto", cmd_fantasmas))
    app.add_handler(CommandHandler("ranking", cmd_ranking))
    app.add_handler(CommandHandler("salseo", cmd_ranking))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CommandHandler("roast", cmd_roast))
    app.add_handler(CommandHandler("poligrafo", cmd_poligrafo))
    app.add_handler(CommandHandler("oraculo", cmd_oraculo))
    app.add_handler(CommandHandler("ruleta", cmd_ruleta))
    app.add_handler(CommandHandler("broma", cmd_broma))
    app.add_handler(CommandHandler("juego", cmd_juego))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_nuevo_miembro))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, on_salida_miembro))
    app.add_handler(MessageHandler(filters.PHOTO, procesar_foto))
    app.add_handler(CallbackQueryHandler(manejar_botones))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, procesar_mensaje))

    app.run_polling()


if __name__ == "__main__":
    main()
