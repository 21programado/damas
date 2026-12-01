// Tablero de damas compartido por el celular (jugador.html) y la TV (tv.html).
// El servidor manda el estado completo; acá solo se dibuja. Cada ficha tiene un id fijo, así que
// al cambiar de casilla se desliza en vez de reaparecer.
class Tablero {
  constructor(el, { color = 1, alClick = null } = {}) {
    this.el = el; this.alClick = alClick; this.color = color; this.fichas = new Map(); this.partida = null;
    el.classList.add("tablero");
    this.capaC = document.createElement("div"); this.capaC.className = "capaC";
    this.capaF = document.createElement("div"); this.capaF.className = "capaF";
    el.append(this.capaC, this.capaF);
    this.construir();
  }
  // El jugador rojo ve el tablero girado: sus fichas siempre quedan abajo.
  pos(r, c) { return this.color === 1 ? [r, c] : [7 - r, 7 - c]; }
  construir() {
    this.capaC.textContent = ""; this.cas = {};
    for (let rr = 0; rr < 8; rr++) for (let cc = 0; cc < 8; cc++) {
      const [r, c] = this.pos(rr, cc);
      const d = document.createElement("div");
      d.className = "cas " + ((rr + cc) % 2 ? "osc" : "clara");
      d.onclick = () => this.alClick && this.alClick(r, c);
      this.capaC.append(d); this.cas[r + "," + c] = d;
    }
  }
  limpiar() { this.capaF.textContent = ""; this.fichas.clear(); }
  fijarColor(color) {
    if (color && color !== this.color) { this.color = color; this.construir(); this.limpiar(); }
  }
  pintar(E, { sel = null, ayuda = false, turno = false } = {}) {
    if (this.partida !== E.partida) { this.limpiar(); this.partida = E.partida; }  // partida nueva: sin animar
    for (const d of Object.values(this.cas)) d.classList.remove("ult", "dest");
    if (E.ultimo) for (const k of [E.ultimo.de, E.ultimo.a]) this.cas[k[0] + "," + k[1]]?.classList.add("ult");
    if (ayuda && turno && sel !== null) for (const l of E.legales) if (l.id === sel) this.cas[l.a[0] + "," + l.a[1]]?.classList.add("dest");
    const movibles = new Set(ayuda && turno && sel === null ? E.legales.map((l) => l.id) : []);

    const ids = new Set();
    for (const p of E.piezas) {
      ids.add(p.id);
      let f = this.fichas.get(p.id);
      const [rr, cc] = this.pos(p.r, p.c);
      if (!f) {
        f = document.createElement("div"); f.innerHTML = "<i></i>";
        f.style.transition = "none"; f.style.left = cc * 12.5 + "%"; f.style.top = rr * 12.5 + "%";
        this.capaF.append(f); this.fichas.set(p.id, f);
        void f.offsetWidth; f.style.transition = "";  // la ficha nueva aparece en su lugar, sin deslizarse
      }
      f.style.left = cc * 12.5 + "%"; f.style.top = rr * 12.5 + "%";
      f.className = "ficha c" + p.color + (p.rey ? " rey" : "") + (p.cap ? " cap" : "") +
                    (p.id === sel ? " sel" : "") + (movibles.has(p.id) ? " mov" : "");
    }
    for (const [id, f] of this.fichas) {
      if (!ids.has(id)) { f.classList.add("fuera"); setTimeout(() => f.remove(), 320); this.fichas.delete(id); }
    }
  }
}
