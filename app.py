"""Web de verificación de Centinela (se aloja en Render, gratis).

Rutas:
  /            -> estado (sirve para el "despertador")
  /verificar   -> inicia sesión con Discord y da Civil + Verificado
  /roblox      -> inicia sesión con Discord y vincula la cuenta de Roblox que el jugador tenga
                  conectada en Discord (Ajustes > Conexiones). Si defines ROBLOX_CLIENT_ID y
                  ROBLOX_CLIENT_SECRET, usa en cambio el inicio de sesión de Roblox (OAuth).
  /callback/discord, /callback/roblox -> retornos de cada inicio de sesión

La web usa el token del bot SOLO para llamadas REST (dar roles y avisar en un canal);
no se conecta como bot, así que no choca con el bot que corre en Bot-Hosting.
"""

import os
import re
import secrets
import unicodedata
from html import escape
from urllib.parse import urlencode

import requests
from flask import Flask, redirect, request, session

# ── Configuración (variables de entorno en Render) ──────────────────────────
BASE_URL = os.environ["BASE_URL"].rstrip("/")
DISCORD_CLIENT_ID = os.environ["DISCORD_CLIENT_ID"]
DISCORD_CLIENT_SECRET = os.environ["DISCORD_CLIENT_SECRET"]
BOT_TOKEN = os.environ["DISCORD_TOKEN"]
GUILD_ID = os.environ["GUILD_ID"]                       # servidor principal
LOG_CHANNEL_ID = os.environ.get("LOG_CHANNEL_ID", "")   # canal donde se avisa al bot del vínculo
ROBLOX_CLIENT_ID = os.environ.get("ROBLOX_CLIENT_ID", "")
ROBLOX_CLIENT_SECRET = os.environ.get("ROBLOX_CLIENT_SECRET", "")
SECRET_KEY = os.environ["SECRET_KEY"]

ROLES_DAR = ("Civil", "Verificado")
ROLES_QUITAR = ("Superviviente", "No verificado", "Entrante")

API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://centinela.local, 1.0)"

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


# ── Utilidades ──────────────────────────────────────────────────────────────
def clave(texto: str) -> str:
    """'✅ Verificado' -> 'verificado' (sin tildes, mayúsculas ni decoración)."""
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c)).lower()
    texto = re.sub(r"^[^\w]+|[^\w]+$", "", texto)
    return re.sub(r"\s+", " ", texto)


def bot(metodo: str, ruta: str, **kwargs):
    return requests.request(
        metodo, API + ruta, timeout=10,
        headers={"Authorization": f"Bot {BOT_TOKEN}", "User-Agent": USER_AGENT}, **kwargs,
    )


def pagina(titulo: str, mensaje: str, ok: bool = True):
    color = "#22c55e" if ok else "#ef4444"
    icono = "✓" if ok else "✕"
    boton = (f'<a class="btn" href="https://discord.com/channels/{escape(GUILD_ID)}">Volver a Discord</a>')
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Verificación de Seguridad · Centinela</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b0e14;
font-family:system-ui,Segoe UI,Arial,sans-serif;color:#cbd5e1}}
.card{{max-width:460px;margin:16px;padding:40px 32px;text-align:center;background:#0f1424;border:1px solid #1e2740;
border-radius:20px}}
.ico{{width:76px;height:76px;line-height:72px;margin:0 auto 20px;border-radius:50%;border:2px solid {color};
color:{color};font-size:38px}}
h1{{color:{color};font-size:26px;margin:0 0 12px}}p{{line-height:1.5;margin:0 0 26px}}
.btn{{display:inline-block;padding:12px 28px;border-radius:10px;background:#5865f2;color:#fff;text-decoration:none;
font-weight:600}}
</style></head><body><div class="card"><div class="ico">{icono}</div><h1>{escape(titulo)}</h1>
<p>{escape(mensaje)}</p>{boton}</div></body></html>"""


def error(mensaje: str, codigo: int = 400):
    return pagina("No se pudo completar", mensaje, ok=False), codigo


# ── Roles ───────────────────────────────────────────────────────────────────
def dar_roles(uid: str):
    """Devuelve (ok, mensaje). Solo verifica a quien aún no lo está."""
    miembro = bot("GET", f"/guilds/{GUILD_ID}/members/{uid}")
    if miembro.status_code == 404:
        return False, "Primero debes entrar al servidor de Discord y luego volver a intentarlo."
    if miembro.status_code != 200:
        return False, "No pude consultar tus datos en el servidor. Inténtalo de nuevo en un momento."
    actuales = set(miembro.json().get("roles", []))

    roles = bot("GET", f"/guilds/{GUILD_ID}/roles")
    if roles.status_code != 200:
        return False, "No pude leer los roles del servidor."
    por_clave = {clave(r["name"]): r["id"] for r in roles.json()}

    quitar = [por_clave[clave(n)] for n in ROLES_QUITAR if clave(n) in por_clave and por_clave[clave(n)] in actuales]
    dar = [por_clave.get(clave(n)) for n in ROLES_DAR]
    if None in dar:
        return False, "Faltan roles en el servidor. Avisa a la administración."
    if not quitar:
        return False, "Ya estás verificado."

    for rid in dar:
        if rid not in actuales and bot("PUT", f"/guilds/{GUILD_ID}/members/{uid}/roles/{rid}").status_code not in (200, 204):
            return False, "Discord rechazó el cambio de roles. Avisa a la administración."
    for rid in quitar:
        bot("DELETE", f"/guilds/{GUILD_ID}/members/{uid}/roles/{rid}")
    return True, ""


def avisar_vinculo(uid: str, roblox_id: str, nombre: str) -> bool:
    """Deja un mensaje en el canal de registro; el bot lo lee y guarda el vínculo."""
    if not LOG_CHANNEL_ID:
        return False
    contenido = (f"🔗 **Vínculo de Roblox** · <@{uid}> → **{nombre}**\n`ROBLOXLINK|{uid}|{roblox_id}|{nombre}`")
    r = bot("POST", f"/channels/{LOG_CHANNEL_ID}/messages",
            json={"content": contenido, "allowed_mentions": {"parse": []}})
    return r.status_code in (200, 201)


# ── Inicio de sesión con Discord ────────────────────────────────────────────
def iniciar(flujo: str):
    session.clear()
    session["flujo"] = flujo
    session["state"] = secrets.token_urlsafe(24)
    params = {
        "client_id": DISCORD_CLIENT_ID, "redirect_uri": f"{BASE_URL}/callback/discord",
        "response_type": "code", "state": session["state"],
        "scope": "identify connections" if flujo == "roblox" else "identify",
    }
    return redirect("https://discord.com/oauth2/authorize?" + urlencode(params))


@app.route("/")
def inicio():
    return "Centinela web activa."


@app.route("/verificar")
def verificar():
    return iniciar("verificar")


@app.route("/roblox")
def roblox():
    return iniciar("roblox")


@app.route("/callback/discord")
def callback_discord():
    if request.args.get("error"):
        return error("Cancelaste la autorización.")
    if not session.get("state") or request.args.get("state") != session.get("state"):
        return error("La sesión caducó. Vuelve a Discord y pulsa el botón otra vez.")

    token = requests.post(
        f"{API}/oauth2/token", timeout=10, headers={"User-Agent": USER_AGENT},
        data={"client_id": DISCORD_CLIENT_ID, "client_secret": DISCORD_CLIENT_SECRET,
              "grant_type": "authorization_code", "code": request.args.get("code", ""),
              "redirect_uri": f"{BASE_URL}/callback/discord"},
    )
    if token.status_code != 200:
        return error("Discord no confirmó la autorización. Inténtalo de nuevo.")
    acceso = {"Authorization": f"Bearer {token.json()['access_token']}", "User-Agent": USER_AGENT}
    usuario = requests.get(f"{API}/users/@me", timeout=10, headers=acceso)
    if usuario.status_code != 200:
        return error("No pude leer tu usuario de Discord.")
    uid = usuario.json()["id"]

    if session.get("flujo") == "verificar":
        ok, motivo = dar_roles(uid)
        session.clear()
        if not ok:
            return error(motivo)
        return pagina("¡Verificación Exitosa!", "Tu cuenta ha sido verificada correctamente y se te han otorgado los accesos. Ya puedes volver a Discord.")

    # Flujo Roblox sin app OAuth: se lee la conexión de Roblox que el jugador tiene en Discord
    if not (ROBLOX_CLIENT_ID and ROBLOX_CLIENT_SECRET):
        conexiones = requests.get(f"{API}/users/@me/connections", timeout=10, headers=acceso)
        if conexiones.status_code != 200:
            return error("No pude leer tus conexiones de Discord. Inténtalo de nuevo.")
        roblox = next((c for c in conexiones.json() if c.get("type") == "roblox"), None)
        if roblox is None or not roblox.get("verified", True):
            session.clear()
            return error("No tienes una cuenta de Roblox conectada en Discord. Ve a Ajustes de usuario → "
                         "Conexiones → Roblox, conéctala y vuelve a pulsar el botón.")
        roblox_id = str(roblox.get("id", ""))
        nombre = re.sub(r"[^A-Za-z0-9_]", "", roblox.get("name") or "")
        session.clear()
        if not roblox_id.isdigit() or not nombre:
            return error("Discord no devolvió los datos de tu cuenta de Roblox.")
        if not avisar_vinculo(uid, roblox_id, nombre):
            return error("No pude registrar el vínculo. Avisa a la administración.", 500)
        return pagina("¡Cuenta vinculada!", f"Tu cuenta de Roblox ({nombre}) quedó vinculada a tu usuario de Discord. Ya puedes volver a Discord.")

    # Flujo Roblox con app OAuth: ahora toca iniciar sesión en Roblox
    session["discord_id"] = uid
    session["state_roblox"] = secrets.token_urlsafe(24)
    params = {
        "client_id": ROBLOX_CLIENT_ID, "redirect_uri": f"{BASE_URL}/callback/roblox",
        "scope": "openid profile", "response_type": "code", "state": session["state_roblox"],
    }
    return redirect("https://apis.roblox.com/oauth/v1/authorize?" + urlencode(params))


@app.route("/callback/roblox")
def callback_roblox():
    if request.args.get("error"):
        return error("Cancelaste la autorización de Roblox.")
    uid = session.get("discord_id")
    if not uid or request.args.get("state") != session.get("state_roblox"):
        return error("La sesión caducó. Vuelve a Discord y pulsa el botón otra vez.")

    token = requests.post(
        "https://apis.roblox.com/oauth/v1/token", timeout=10,
        data={"client_id": ROBLOX_CLIENT_ID, "client_secret": ROBLOX_CLIENT_SECRET,
              "grant_type": "authorization_code", "code": request.args.get("code", ""),
              "redirect_uri": f"{BASE_URL}/callback/roblox"},
    )
    if token.status_code != 200:
        return error("Roblox no confirmó la autorización. Inténtalo de nuevo.")
    info = requests.get("https://apis.roblox.com/oauth/v1/userinfo", timeout=10,
                        headers={"Authorization": f"Bearer {token.json()['access_token']}"})
    if info.status_code != 200:
        return error("No pude leer tu cuenta de Roblox.")
    datos = info.json()
    roblox_id = str(datos.get("sub", ""))
    nombre = re.sub(r"[^A-Za-z0-9_]", "", datos.get("preferred_username") or datos.get("name") or "")
    if not roblox_id.isdigit() or not nombre:
        return error("Roblox no devolvió los datos esperados.")

    session.clear()
    if not avisar_vinculo(uid, roblox_id, nombre):
        return error("No pude registrar el vínculo. Avisa a la administración.", 500)
    return pagina("¡Cuenta vinculada!", f"Tu cuenta de Roblox ({nombre}) quedó vinculada a tu usuario de Discord. Ya puedes volver a Discord.")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
