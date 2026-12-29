#!/usr/bin/env node
/*
 * Data Rescue engine - browser/Node implementation of the same rules as
 * projects/studio-demos/data-rescue/clean_catalog.py (the Python demo).
 *
 * Rules (identical to the Python version):
 *  - whitespace trimmed and collapsed everywhere
 *  - SKU is the key: exact duplicates collapse to one row; rows that disagree
 *    on a field keep the most complete version (non-empty wins)
 *  - rows with no SKU cannot be keyed -> quarantine with a reason
 *  - price: "$1,299.00", "1299", "USD 45.50", "1,299.50", "12.5" -> 2dp;
 *    unparseable values ("N/A") are left empty and flagged, never invented
 *  - dates: 2024-03-01, 03/02/2024 (MM/DD/YYYY), "1 Mar 2024", 2024-3-5 -> ISO;
 *    impossible dates (2024-13-40) are quarantined
 *  - email: lowercased and spaces removed; "bob[at]acme.com" is not silently
 *    fixed -> flagged (the field is left empty in the clean file)
 *  - stock: "seven" -> empty + flagged; empty stays empty
 *
 * Pure functions, no I/O, no network. Safe to run in a browser (client-side).
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DataRescue = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const MONTHS = {
    jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6,
    jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12
  };

  const FIELDS = ["sku", "name", "price", "updated", "email", "stock"];
  const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

  function norm(s) {
    return String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  }

  function parsePrice(s) {
    const t = norm(s).replace(/USD/g, "").replace(/\$/g, "").replace(/ /g, "");
    if (!t) return null;
    let x = t;
    if (/^\d{1,3}(,\d{3})+(\.\d+)?$/.test(x)) x = x.replace(/,/g, "");
    else if (/^\d+,\d+$/.test(x)) x = x.replace(",", ".");
    if (!/^\d+(\.\d+)?$/.test(x)) return null;
    // 2 decimal places, without floating-point surprises on the output string
    const [i, f] = x.split(".");
    const frac = (f || "").padEnd(2, "0").slice(0, 2);
    return i + "." + frac;
  }

  function isRealDate(y, m, d) {
    if (m < 1 || m > 12 || d < 1 || d > 31) return false;
    const dt = new Date(Date.UTC(y, m - 1, d));
    return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
  }

  function parseDate(s) {
    const t = norm(s);
    let m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(t);
    if (m) {
      const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
      return isRealDate(y, mo, d) ? `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}` : null;
    }
    m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t);
    if (m) {
      // Python tries MM/DD/YYYY before DD/MM/YYYY - same order here
      let mo = Number(m[1]), d = Number(m[2]), y = Number(m[3]);
      if (isRealDate(y, mo, d)) return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      mo = Number(m[2]); d = Number(m[1]);
      if (isRealDate(y, mo, d)) return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      return null;
    }
    m = /^(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})$/.exec(t);
    if (m) {
      const mo = MONTHS[m[2].slice(0, 3).toLowerCase()];
      const y = Number(m[3]), d = Number(m[1]);
      if (mo && isRealDate(y, mo, d)) return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      return null;
    }
    return null;
  }

  // Minimal RFC4180 CSV reader: quoted fields, escaped quotes, commas, newlines.
  function parseCSV(text) {
    const src = String(text).replace(/^\uFEFF/, "");
    const rows = [];
    let row = [], field = "", inQuotes = false;
    for (let i = 0; i < src.length; i++) {
      const c = src[i];
      if (inQuotes) {
        if (c === '"') {
          if (src[i + 1] === '"') { field += '"'; i++; }
          else inQuotes = false;
        } else field += c;
      } else if (c === '"') {
        inQuotes = true;
      } else if (c === ",") {
        row.push(field); field = "";
      } else if (c === "\n") {
        row.push(field); rows.push(row); row = []; field = "";
        if (src[i + 1] === "\r") i++;
      } else if (c === "\r") {
        if (src[i + 1] === "\n") i++;
        row.push(field); rows.push(row); row = []; field = "";
      } else field += c;
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    // drop a trailing empty line
    while (rows.length && rows[rows.length - 1].length === 1 && rows[rows.length - 1][0] === "") rows.pop();
    if (!rows.length) return [];
    const header = rows.shift().map(norm);
    return rows.filter(r => r.some(v => v !== "")).map(r => {
      const o = {};
      header.forEach((h, i) => { o[h] = r[i] === undefined ? "" : r[i]; });
      return o;
    });
  }

  function rescue(text) {
    const rows = parseCSV(text);
    const fixes = Object.create(null);
    const flags = [];       // {sku, field, value, reason}
    const quarantine = [];  // {row, reason}
    const clean = Object.create(null);

    const bump = (k) => { fixes[k] = (fixes[k] || 0) + 1; };

    for (const raw of rows) {
      const r = {};
      for (const k of Object.keys(raw)) r[k] = norm(raw[k]);
      // tolerate missing optional columns instead of throwing (the Python demo
      // assumes them; a public tool must not crash on a short header)
      for (const k of FIELDS) if (!(k in r)) r[k] = "";

      if (!r.sku) {
        quarantine.push({ row: raw, reason: "no SKU - cannot be keyed" });
        continue;
      }

      let priceS;
      const price = parsePrice(r.price);
      if (price === null) {
        if (r.price) {
          bump("price unparseable -> left empty");
          flags.push({ sku: r.sku, field: "price", value: r.price, reason: "unparseable" });
        }
        priceS = "";
      } else {
        priceS = price;
        if (priceS !== r.price) bump("price normalized");
      }

      const date = parseDate(r.updated);
      if (date === null) {
        quarantine.push({ row: raw, reason: `impossible date ${JSON.stringify(r.updated)}` });
        continue;
      }
      if (date !== r.updated) bump("date normalized");

      const email = r.email.toLowerCase().replace(/ /g, "");
      if (email !== r.email) bump("email normalized");
      let emailFixed = email;
      if (!EMAIL_RE.test(email)) {
        flags.push({ sku: r.sku, field: "email", value: r.email, reason: "not a valid address" });
        emailFixed = "";
      }

      let stock = r.stock;
      if (stock && !/^\d+$/.test(stock)) {
        flags.push({ sku: r.sku, field: "stock", value: stock, reason: "not a number -> left empty" });
        bump("stock non-numeric -> left empty");
        stock = "";
      }

      const row = { sku: r.sku, name: r.name, price: priceS, updated: date, email: emailFixed, stock };

      if (clean[r.sku]) {
        bump("duplicate SKU merged");
        const old = clean[r.sku];
        for (const k of FIELDS) if (!old[k] && row[k]) old[k] = row[k];
      } else {
        clean[r.sku] = row;
      }
    }

    const cleanRows = Object.keys(clean).sort().map(sku => clean[sku]);
    return {
      inputRows: rows.length,
      clean: cleanRows,
      quarantine,
      fixes,
      flags,
      cleanCount: cleanRows.length,
      quarantineCount: quarantine.length
    };
  }

  function toCSV(rows) {
    const esc = (v) => {
      const s = String(v == null ? "" : v);
      return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
    };
    return [FIELDS.join(",")].concat(rows.map(r => FIELDS.map(k => esc(r[k])).join(","))).join("\n") + "\n";
  }

  function dictText(obj) {
    return "{" + Object.keys(obj).map(k => JSON.stringify(k) + ": " + JSON.stringify(obj[k])).join(", ") + "}";
  }

  function reportText(r) {
    const lines = ["# Data Rescue report", "",
      `input rows: ${r.inputRows}  ->  clean: ${r.cleanCount}  quarantined: ${r.quarantineCount}`, "",
      "## Fixes applied", ""];
    const fixKeys = Object.keys(r.fixes).sort();
    lines.push(...(fixKeys.length ? fixKeys.map(k => `- ${k}: ${r.fixes[k]}`) : ["- none"]));
    lines.push("", "## Flagged (kept, but a human should look)", "");
    lines.push(...(r.flags.length ? r.flags.map(f => `- ${f.sku} ${f.field}=${JSON.stringify(f.value)}: ${f.reason}`) : ["- none"]));
    lines.push("", "## Quarantined", "");
    lines.push(...(r.quarantine.length ? r.quarantine.map(q => `- ${q.reason}: ${dictText(q.row)}`) : ["- none"]));
    return lines.join("\n") + "\n";
  }

  return { rescue, toCSV, reportText, parseCSV, norm, parsePrice, parseDate, FIELDS };
});
