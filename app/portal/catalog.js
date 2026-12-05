/* Catalog import: rows pasted from Excel/Google Sheets (tabs) or a CSV file. */
(function (root) {
  const COLUMNS = {
    name: ["servicio", "producto", "nombre", "item"],
    description: ["descripcion", "detalle", "que incluye"],
    price: ["precio", "costo", "tarifa"],
    duration: ["duracion", "tiempo"],
    keywords: ["palabras clave", "palabras", "como lo piden", "sinonimos"],
  };
  const plain = (text) => String(text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();

  function splitLine(line, separator) {
    if (separator === "\t") return line.split("\t");
    const cells = [];
    let cell = "", quoted = false;
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (quoted && c === '"' && line[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = !quoted;
      else if (c === separator && !quoted) { cells.push(cell); cell = ""; }
      else cell += c;
    }
    cells.push(cell);
    return cells;
  }

  function parse(text) {
    const lines = String(text ?? "").replace(/^﻿/, "").split(/\r?\n/).filter((l) => l.trim());
    if (!lines.length) return {rows: [], errors: ["No hay filas. Copia la tabla con sus encabezados."]};
    const head = lines[0];
    // Peruvian Excel exports CSV with ";"; pasted cells come with tabs.
    const separator = head.includes("\t") ? "\t" : (head.split(";").length > head.split(",").length ? ";" : ",");
    const headers = splitLine(head, separator).map(plain);
    const index = {};
    for (const [field, names] of Object.entries(COLUMNS)) {
      const found = headers.findIndex((h) => names.includes(h));
      if (found >= 0) index[field] = found;
    }
    if (index.name === undefined) return {rows: [], errors: ['Falta la columna "Servicio" (o "Producto") en la primera fila.']};
    const rows = [], errors = [];
    lines.slice(1).forEach((line, n) => {
      const cells = splitLine(line, separator);
      const row = {};
      for (const field of Object.keys(COLUMNS)) row[field] = index[field] === undefined ? "" : String(cells[index[field]] ?? "").trim();
      const at = `Fila ${n + 2}`;
      if (!row.name) return errors.push(`${at}: sin nombre de servicio.`);
      if (row.name.length > 150) return errors.push(`${at}: el nombre supera 150 caracteres.`);
      for (const field of ["price", "duration", "keywords"]) {
        if (row[field].length > 200) return errors.push(`${at}: un dato supera 200 caracteres.`);
      }
      rows.push(row);
    });
    return {rows, errors};
  }

  function toEntry(row) {
    const attributes = [{key: "servicio", label: "Servicio", value: row.keywords || row.name}];
    if (row.price) attributes.push({key: "precio", label: "Precio", value: row.price});
    if (row.duration) attributes.push({key: "duracion", label: "Duración", value: row.duration});
    const content = [
      `Servicio: ${row.name}.`,
      row.description && `${row.description.replace(/\.$/, "")}.`,
      row.duration && `Duración: ${row.duration}.`,
      row.price && `Precio: ${row.price}.`,
    ].filter(Boolean).join(" ");
    return {title: row.name, content, metadata: {catalog_item: {name: row.name, attributes}}};
  }

  const api = {parse, toEntry};
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.LuriCatalog = api;
})(typeof window !== "undefined" ? window : globalThis);
