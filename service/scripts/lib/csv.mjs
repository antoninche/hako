/**
 * CSV pour Excel en français : UTF-8 avec BOM, séparateur « ; », fins de
 * ligne CRLF. Une cellule qui commence par = + - @ (ou une tabulation, un
 * retour chariot) reçoit une apostrophe devant : le tableur ne l'exécute pas
 * comme une formule.
 */

/**
 * @param {unknown} value
 * @returns {string}
 */
export function csvCell(value) {
  if (value === null || value === undefined) return '';
  let text = String(value);
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  if (/[;"\r\n]/.test(text)) text = `"${text.replace(/"/g, '""')}"`;
  return text;
}

/**
 * @param {readonly Record<string, unknown>[]} rows
 * @param {readonly string[]} columns
 * @returns {string}
 */
export function toCsv(rows, columns) {
  const lines = [columns.map(csvCell).join(';')];
  for (const row of rows) lines.push(columns.map((column) => csvCell(row[column])).join(';'));
  return `\uFEFF${lines.join('\r\n')}\r\n`;
}
