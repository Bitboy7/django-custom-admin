const fs = require("fs");
const path = require("path");
const tour = require("../centro-sat-tour.js");

function memoryStorage() {
  const values = {};
  return {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(values, k) ? values[k] : null),
    setItem: (k, v) => { values[k] = String(v); },
  };
}

const TEMPLATE = fs.readFileSync(
  path.join(__dirname, "../../../templates/admin/ventas/centro_sat.html"),
  "utf8"
);
const TABS = ["descargar", "explorar", "validar", "lista69b"];

describe("Centro SAT tour", () => {
  test("storage key is versioned and per user", () => {
    expect(tour.storageKey(7)).toBe("csat-tour:v1:7:completed");
    expect(tour.storageKey(7)).not.toBe(tour.storageKey(8));
    expect(tour.storageKey("")).toBe("csat-tour:v1:anon:completed");
  });

  test("marks completion per user", () => {
    const storage = memoryStorage();
    expect(tour.isCompleted("7", storage)).toBe(false);
    expect(tour.markCompleted("7", storage)).toBe(true);
    expect(tour.isCompleted("7", storage)).toBe(true);
    expect(tour.isCompleted("8", storage)).toBe(false);
  });

  test("every step names a real tab and has copy", () => {
    expect(tour.PASOS.length).toBeGreaterThanOrEqual(10);
    tour.PASOS.forEach((p) => {
      expect(TABS).toContain(p.tab);
      expect(p.title).toBeTruthy();
      expect(p.text).toBeTruthy();
    });
    // Recorre las cuatro pestañas.
    expect(new Set(tour.PASOS.map((p) => p.tab)).size).toBe(TABS.length);
  });

  test("every step target exists exactly once in the template", () => {
    tour.PASOS.forEach((p) => {
      const hits = TEMPLATE.split(`data-tour="${p.target}"`).length - 1;
      expect({ target: p.target, hits }).toEqual({ target: p.target, hits: 1 });
    });
    expect(TEMPLATE).toContain("data-csat-tour-start");
  });

  test("steps open their tab lazily, when driver resolves the element", () => {
    const abiertas = [];
    const raiz = { querySelector: () => null };
    const steps = tour.buildSteps(raiz, (tab) => abiertas.push(tab));

    expect(abiertas).toEqual([]); // nada se abre al construir
    expect(typeof steps[8].element).toBe("function");
    expect(steps[8].element()).toBeUndefined(); // sin elemento: popover centrado
    expect(abiertas).toEqual([tour.PASOS[8].tab]);
  });
});
