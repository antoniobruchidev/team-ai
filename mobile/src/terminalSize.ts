// Shared by the terminal feed and the terminal page (bundled into it): keep it free of imports.

/** A terminal size worth drawing: whole numbers of columns and rows from 1 to 1000. */
export function validSize(cols: unknown, rows: unknown): boolean {
  const ok = (n: unknown) => typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 1000;
  return ok(cols) && ok(rows);
}
