import os
import socket
import sys
import threading
import time
import webbrowser

from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit, join_room

# Con --noconsole no existen stdin/stdout/stderr: se reemplazan para que print() y el log no fallen
CON_CONSOLA = sys.stdin is not None and sys.stdout is not None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def recurso(ruta):
    """Ruta de un archivo (templates, static): funciona con `python server.py` y dentro del .exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, ruta)


app = Flask(__name__, template_folder=recurso("templates"), static_folder=recurso("static"))
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

# ---------- Reglas (tocá acá para cambiar la variante) ----------
# Damas clásicas (españolas): tablero 8x8, los peones avanzan y capturan hacia adelante, la dama
# se mueve y captura a cualquier distancia en diagonal, la captura es obligatoria y hay que tomar
# el camino que captura más fichas.
CAPTURA_ATRAS_PEONES = False  # True = los peones también capturan hacia atrás (damas brasileñas)
LEY_MAYORIA = True            # True = obligatorio elegir la captura que toma más fichas
JUGADAS_SIN_AVANCE = 40       # tablas tras 40 medias jugadas (20 por bando) sin captura ni movimiento de peón
GRACIA_RECONEXION = 90        # segundos que se le guarda el lugar a quien se desconecta en plena partida

DIAGONALES = [(-1, -1), (-1, 1), (1, -1), (1, 1)]
NOMBRE = {1: "azul", 2: "rojo"}


def dentro(r, c):
    return 0 <= r < 8 and 0 <= c < 8


def avance(color):  # el azul (color 1) empieza abajo y sube; el rojo (color 2) baja
    return -1 if color == 1 else 1


def fila_corona(color):
    return 0 if color == 1 else 7


def posicion_inicial():
    piezas, n = [], 1
    for r in range(8):
        for c in range(8):
            if (r + c) % 2 == 1 and (r <= 2 or r >= 5):
                piezas.append({"id": n, "r": r, "c": c, "color": 2 if r <= 2 else 1, "rey": False, "cap": False})
                n += 1
    return piezas


# ---------- Generación de jugadas ----------
def saltos(tab, pos, color, rey, capt):
    """Capturas posibles desde pos: lista de (casilla de la pieza capturada, casilla de llegada)."""
    res = []
    dirs = DIAGONALES if (rey or CAPTURA_ATRAS_PEONES) else [(avance(color), -1), (avance(color), 1)]
    for dr, dc in dirs:
        r, c = pos[0] + dr, pos[1] + dc
        if rey:
            while dentro(r, c) and (r, c) not in tab:  # la dama se desliza por las casillas vacías
                r, c = r + dr, c + dc
        if not dentro(r, c) or (r, c) not in tab:
            continue
        objetivo = (r, c)
        if tab[objetivo]["color"] == color or objetivo in capt:  # propia, o ya capturada en esta jugada
            continue
        r2, c2 = r + dr, c + dc
        while dentro(r2, c2) and (r2, c2) not in tab:
            res.append((objetivo, (r2, c2)))
            if not rey:
                break
            r2, c2 = r2 + dr, c2 + dc
    return res


def secuencias(tab, pos, color, rey, capt=frozenset(), camino=()):
    """Todas las jugadas de captura completas (no se puede parar mientras se pueda seguir capturando)."""
    opciones = saltos(tab, pos, color, rey, capt)
    if not opciones:
        return [(camino, capt)] if camino else []
    out = []
    for objetivo, destino in opciones:
        out += secuencias(tab, destino, color, rey, capt | {objetivo}, camino + (destino,))
    return out


def calcular_legales(piezas, color):
    """Devuelve (lista de jugadas completas, ¿son capturas obligatorias?)."""
    tab = {(p["r"], p["c"]): p for p in piezas}
    seqs = []
    for p in piezas:
        if p["color"] != color:
            continue
        pos = (p["r"], p["c"])
        sin_la_pieza = {k: v for k, v in tab.items() if k != pos}  # su casilla de origen queda libre
        for camino, capt in secuencias(sin_la_pieza, pos, color, p["rey"]):
            seqs.append({"id": p["id"], "camino": camino, "capt": capt})
    if seqs:
        if LEY_MAYORIA:
            mayor = max(len(s["capt"]) for s in seqs)
            seqs = [s for s in seqs if len(s["capt"]) == mayor]
        return seqs, True
    for p in piezas:
        if p["color"] != color:
            continue
        dirs = DIAGONALES if p["rey"] else [(avance(color), -1), (avance(color), 1)]
        for dr, dc in dirs:
            r, c = p["r"] + dr, p["c"] + dc
            while dentro(r, c) and (r, c) not in tab:
                seqs.append({"id": p["id"], "camino": ((r, c),), "capt": frozenset()})
                if not p["rey"]:
                    break
                r, c = r + dr, c + dc
    return seqs, False


# ---------- Estado de la partida ----------
jugadores = {}  # sid -> token del navegador
colores = {}    # token -> color (1 azul, 2 rojo): el lugar de cada jugador, aunque se reconecte
ausentes = {}   # token -> hora en que se desconectó en plena partida

J = {"seqs": [], "camino": (), "id": None, "caps": [], "origen": None, "peon": False}

estado = {
    "partida": 0, "fase": "espera",  # espera | juego | fin
    "piezas": posicion_inicial(), "turno": 1, "legales": [], "obligatoria": False, "parcial": None,
    "ultimo": None, "ganador": None, "motivo": "", "n1": 12, "n2": 12, "sin_avance": 0,
    "presentes": [], "listos": [],
}


def ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


URL_MANDO = f"http://{ip_local()}:5000"


def enviar():
    socketio.emit("estado", estado)


def color_de(sid):
    return colores.get(jugadores.get(sid), 0)


def colores_presentes():
    return sorted({colores[t] for t in jugadores.values() if t in colores})


def pieza_por_id(pid):
    return next(p for p in estado["piezas"] if p["id"] == pid)


def contar():
    for color in (1, 2):
        estado[f"n{color}"] = sum(1 for p in estado["piezas"] if p["color"] == color)


def actualizar_legales():
    """Jugadas que se pueden hacer ahora (si hay una captura a medias, solo sigue esa ficha)."""
    e, lista, vistos, k = estado, [], set(), len(J["camino"])
    if e["fase"] == "juego":
        for s in J["seqs"]:
            if len(s["camino"]) <= k or s["camino"][:k] != J["camino"]:
                continue
            if J["id"] is not None and s["id"] != J["id"]:
                continue
            clave = (s["id"], s["camino"][k])
            if clave in vistos:
                continue
            vistos.add(clave)
            p = pieza_por_id(s["id"])
            lista.append({"id": s["id"], "de": [p["r"], p["c"]], "a": list(s["camino"][k])})
    e["legales"] = lista
    e["parcial"] = J["id"]


def nueva_partida():
    e = estado
    if e["fase"] == "fin":  # revancha: se intercambian los colores
        for t in colores:
            colores[t] = 3 - colores[t]
        for sid, t in jugadores.items():
            socketio.emit("rol", {"color": colores.get(t, 0)}, to=sid)
    e.update(partida=e["partida"] + 1, fase="juego", piezas=posicion_inicial(), turno=1, ganador=None,
             motivo="", ultimo=None, sin_avance=0, listos=[], presentes=colores_presentes())
    J.update(camino=(), id=None, caps=[], origen=None, peon=False)
    contar()
    J["seqs"], e["obligatoria"] = calcular_legales(e["piezas"], 1)
    actualizar_legales()
    enviar()


def terminar_partida(ganador, motivo):
    estado.update(fase="fin", ganador=ganador, motivo=motivo, listos=[])
    socketio.emit("sonido", {"tipo": "victoria"})


def captura_entre(p, a):
    """Pieza rival que se salta al ir de la posición actual de p hasta a (o None si es un paso simple)."""
    de = (p["r"], p["c"])
    tab = {(q["r"], q["c"]): q for q in estado["piezas"] if q["id"] != p["id"]}
    dr, dc = (a[0] > de[0]) - (a[0] < de[0]), (a[1] > de[1]) - (a[1] < de[1])
    r, c = de[0] + dr, de[1] + dc
    while (r, c) != a:
        if (r, c) in tab:
            return tab[(r, c)]
        r, c = r + dr, c + dc
    return None


def terminar_turno(p):
    e = estado
    hubo_captura = bool(J["caps"])
    e["piezas"] = [q for q in e["piezas"] if q["id"] not in J["caps"]]  # las capturadas se retiran recién ahora
    if not p["rey"] and p["r"] == fila_corona(p["color"]):
        p["rey"] = True
        socketio.emit("sonido", {"tipo": "corona"})
    e["ultimo"] = {"de": J["origen"], "a": [p["r"], p["c"]]}
    e["sin_avance"] = 0 if (hubo_captura or J["peon"]) else e["sin_avance"] + 1
    J.update(camino=(), id=None, caps=[], origen=None, peon=False)
    e["turno"] = 3 - p["color"]
    contar()
    J["seqs"], e["obligatoria"] = calcular_legales(e["piezas"], e["turno"])
    if not J["seqs"]:
        sin_fichas = e[f"n{e['turno']}"] == 0
        terminar_partida(p["color"], "se quedó sin fichas" if sin_fichas else "no tiene movimientos")
    elif e["sin_avance"] >= JUGADAS_SIN_AVANCE:
        terminar_partida(0, f"{JUGADAS_SIN_AVANCE // 2} jugadas sin capturas ni avance de peones")
    actualizar_legales()
    enviar()


def intentar_mover(color, de, a):
    """Aplica un salto de una ficha. Devuelve None si se aceptó, o el texto del error."""
    e = estado
    if e["fase"] != "juego":
        return "La partida no está en juego"
    if len(colores_presentes()) < 2:
        return "Falta un jugador"
    if e["turno"] != color:
        return "No es tu turno"
    if J["id"] is not None:
        p = pieza_por_id(J["id"])
        if (p["r"], p["c"]) != de:
            return "Seguí capturando con la misma ficha"
    else:
        p = next((q for q in e["piezas"] if (q["r"], q["c"]) == de and q["color"] == color), None)
        if p is None:
            return "Elegí una de tus fichas"
    k = len(J["camino"])
    candidatas = [s for s in J["seqs"] if s["id"] == p["id"] and len(s["camino"]) > k
                  and s["camino"][:k] == J["camino"] and s["camino"][k] == a]
    if not candidatas:
        if not e["obligatoria"]:
            return "Movimiento no válido"
        if any(s["id"] == p["id"] for s in J["seqs"]):
            return "Ese no es un camino de captura válido"
        return "Captura obligatoria" + (": hay que tomar la mayor cantidad de fichas" if LEY_MAYORIA else "")

    if J["id"] is None:
        J.update(origen=[p["r"], p["c"]], peon=not p["rey"])
    capturada = captura_entre(p, a)
    if capturada:
        capturada["cap"] = True  # sigue en el tablero (bloquea) hasta terminar la jugada
        J["caps"].append(capturada["id"])
    p["r"], p["c"] = a
    J["camino"] += (a,)
    J["id"] = p["id"]
    socketio.emit("sonido", {"tipo": "captura" if capturada else "mover"})
    sigue = any(s["id"] == p["id"] and len(s["camino"]) > k + 1 and s["camino"][:k + 1] == J["camino"]
                for s in J["seqs"])
    if sigue:
        actualizar_legales()
        enviar()
    else:
        terminar_turno(p)
    return None


def actualizar_presentes():
    estado["presentes"] = colores_presentes()
    estado["listos"] = [c for c in estado["listos"] if c in estado["presentes"]]


def liberar_ausentes():
    ahora = time.time()
    for t, desde in list(ausentes.items()):
        if ahora - desde > GRACIA_RECONEXION:
            colores.pop(t, None)
            ausentes.pop(t, None)


def mantener_pantalla(activa):
    """Windows: mientras hay jugadores conectados evita que se apague la pantalla o se suspenda la PC."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x3 if activa else 0))
    except Exception:
        pass  # no es Windows


def bucle_pantalla():
    while True:
        mantener_pantalla(bool(jugadores))
        socketio.sleep(5)


@app.route("/")
def jugador():
    return render_template("jugador.html")


@app.route("/tv")
def tv():
    return render_template("tv.html")


@socketio.on("connect")
def conectar():
    if request.args.get("tipo") == "tv":
        join_room("tv")
        emit("info", {"url": URL_MANDO})
        emit("estado", estado)
        return

    token = (request.args.get("token") or request.sid)[:64]
    color = 0
    if token in colores:  # vuelve alguien que ya tenía lugar (recarga, o el celular se durmió)
        color = colores[token]
        for sid in [s for s, t in jugadores.items() if t == token]:
            del jugadores[sid]
            socketio.emit("rol", {"color": 0}, to=sid)  # la pestaña vieja deja de jugar
    else:
        liberar_ausentes()
        libres = [c for c in (1, 2) if c not in colores.values()]
        if libres:
            color = colores[token] = libres[0]
    if color:
        jugadores[request.sid] = token
        ausentes.pop(token, None)
    emit("rol", {"color": color})
    actualizar_presentes()
    enviar()


@socketio.on("disconnect")
def desconectar():
    token = jugadores.pop(request.sid, None)
    if token is None:
        return
    if estado["fase"] == "juego":
        ausentes[token] = time.time()  # se le guarda el lugar un rato
    else:
        colores.pop(token, None)
    actualizar_presentes()
    enviar()


@socketio.on("mover")
def mover(data):
    color = color_de(request.sid)
    if not color:
        return
    try:
        de, a = tuple(int(x) for x in data["de"]), tuple(int(x) for x in data["a"])
        if len(de) != 2 or len(a) != 2:
            return
    except (KeyError, TypeError, ValueError):
        return
    error = intentar_mover(color, de, a)
    if error:
        emit("aviso", {"msg": error})


@socketio.on("listo")
def listo():
    color = color_de(request.sid)
    if not color or estado["fase"] == "juego" or len(colores_presentes()) < 2:
        return
    if color not in estado["listos"]:
        estado["listos"].append(color)
    if len(estado["listos"]) == 2:
        nueva_partida()
    else:
        enviar()


@socketio.on("rendirse")
def rendirse():
    color = color_de(request.sid)
    if color and estado["fase"] == "juego":
        terminar_partida(3 - color, f"el {NOMBRE[color]} abandonó")
        actualizar_legales()
        enviar()


@socketio.on("revancha")
def revancha():  # lo usa la TV (quien maneja la PC): empieza sin esperar a los jugadores
    if estado["fase"] != "juego" and len(colores_presentes()) == 2:
        nueva_partida()


@socketio.on("apagar")
def apagar():
    """Cierra el servidor. Solo lo acepta la propia PC (127.0.0.1), no los celulares de la red."""
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return
    socketio.emit("aviso", {"msg": "Servidor cerrado."})
    threading.Timer(0.6, lambda: os._exit(0)).start()


if __name__ == "__main__":
    try:
        print(f"\n  TV:      {URL_MANDO}/tv\n  Celular: {URL_MANDO}\n")
        print("  Para cerrar el juego, cerrá esta ventana.\n")
        socketio.start_background_task(bucle_pantalla)
        threading.Timer(1.2, lambda: webbrowser.open("http://127.0.0.1:5000/tv")).start()
        try:
            socketio.run(app, host="0.0.0.0", port=5000, allow_unsafe_werkzeug=True)
        except TypeError:  # versiones viejas de Flask-SocketIO no conocen ese parámetro
            socketio.run(app, host="0.0.0.0", port=5000)
    except Exception as err:  # que la ventana no desaparezca sin explicar qué pasó
        texto = f"No se pudo iniciar el servidor: {err}\n(¿Ya hay otra copia del juego abierta usando el puerto 5000?)"
        if CON_CONSOLA:
            print("\n  " + texto.replace("\n", "\n  "))
            input("\n  Presioná Enter para cerrar...")
        else:  # sin consola: ventana de aviso de Windows
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, texto, "Damas en red local", 0x10)
            except Exception:
                pass
