import os
import re
import io
import json
import html
import random
import asyncio
import logging
from datetime import datetime

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatMember, BotCommand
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


# --- PERSISTENCIA DE DATOS ---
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
        "juegos_activos": True,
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


def nombre_bonito(user) -> str:
    if not user:
        return "Alguien"
    if user.username:
        return f"@{user.username}"
    return user.first_name or "Usuario"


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
    })
    actual["nombre"] = user.first_name or actual["nombre"]
    actual["etiqueta"] = nombre_bonito(user)
    actual["ultima_vez"] = datetime.now().isoformat()
    if sumar_msg:
        actual["mensajes"] = actual.get("mensajes", 0) + 1
    datos["miembros"][uid] = actual


# --- PERMISOS (ÁNGEL PROPIETARIO Y ADMINS) ---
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


# --- CEREBRO IA (GEMINI CON RESPALDO AUTOMÁTICO) ---
async def consultar_ia(datos: dict, instruccion: str, incluir_historial: bool = True) -> str:
    modo = datos.get("personalidad", "adaptativo")
    system_prompt = PERSONALIDADES.get(modo, PERSONALIDADES["adaptativo"])["prompt"]

    contexto_chat = ""
    if incluir_historial and datos.get("historial_chat"):
        ultimos = datos["historial_chat"][-12:]
        lineas = [f"- {m['autor']}: {m['texto']}" for m in ultimos]
        contexto_chat = "\n\nÚltimos mensajes del grupo para contexto:\n" + "\n".join(lineas)

    prompt_final = f"{system_prompt}{contexto_chat}\n\nTarea actual: {instruccion}"

    if GEMINI_API_KEY:
        payload = {
            "contents": [{"parts": [{"text": prompt_final}]}],
            "generationConfig": {
                "temperature": 0.9,
                "maxOutputTokens": 220,
            },
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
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
            ("💖 ESTRELLA DE EL REFUGIO 💖", "Pat
