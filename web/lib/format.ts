// Formatting per DESIGN.md section 3: Indian grouping, dates as 27 Nov 2026, times in IST.
// Written by hand so the result does not depend on the machine's locale data or time zone.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const IST_OFFSET_MS = 330 * 60 * 1000;
// ISO 8601 with a zone: Z or +hh:mm. A time with no zone is refused, it is not an instant.
const ISO_INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;
const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** 1234567 becomes "12,34,567". A fraction is kept as given. */
export function formatIndianNumber(value: number): string {
  if (!Number.isFinite(value)) throw new RangeError("Not a finite number.");
  const sign = value < 0 ? "-" : "";
  const [whole = "0", fraction] = String(Math.abs(value)).split(".");
  const lastThree = whole.slice(-3);
  const rest = whole.slice(0, -3);
  const grouped = rest ? `${rest.replace(/\B(?=(\d{2})+(?!\d))/g, ",")},${lastThree}` : lastThree;
  return sign + grouped + (fraction ? `.${fraction}` : "");
}

export function isIsoInstant(value: string): boolean {
  return ISO_INSTANT.test(value) && !Number.isNaN(Date.parse(value));
}

function istParts(iso: string) {
  if (!isIsoInstant(iso)) throw new RangeError("Not an ISO 8601 time with a zone.");
  const ist = new Date(Date.parse(iso) + IST_OFFSET_MS);
  return {
    day: ist.getUTCDate(),
    month: MONTHS[ist.getUTCMonth()]!,
    year: ist.getUTCFullYear(),
    hours: String(ist.getUTCHours()).padStart(2, "0"),
    minutes: String(ist.getUTCMinutes()).padStart(2, "0"),
  };
}

/** "31 Oct 2026", the date in IST. */
export function formatDate(iso: string): string {
  const p = istParts(iso);
  return `${p.day} ${p.month} ${p.year}`;
}

/** "31 Oct 2026, 14:22 IST". */
export function formatDateTimeIst(iso: string): string {
  const p = istParts(iso);
  return `${p.day} ${p.month} ${p.year}, ${p.hours}:${p.minutes} IST`;
}

export function isIsoDate(value: string): boolean {
  const m = ISO_DATE.exec(value);
  if (!m) return false;
  const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
}

/** A calendar date, YYYY-MM-DD, as "31 Oct 2026". No zone shift: it is a date, not an instant. */
export function formatIsoDate(value: string): string {
  if (!isIsoDate(value)) throw new RangeError("Not a YYYY-MM-DD date.");
  const [year, month, day] = value.split("-").map(Number) as [number, number, number];
  return `${day} ${MONTHS[month - 1]} ${year}`;
}

/** A month, YYYY-MM, as "Dec 2023". */
export function formatMonth(value: string): string {
  const m = /^(\d{4})-(0[1-9]|1[0-2])$/.exec(value);
  if (!m) throw new RangeError("Not a YYYY-MM month.");
  return `${MONTHS[Number(m[2]) - 1]} ${m[1]}`;
}

/**
 * A share from 0 to 1 as a percent with one decimal: 0.985007 is "98.5%". Rounded down, so a
 * share short of 1 never reads as 100% and a share above 0 never reads as 0%.
 */
export function formatShare(share: number): string {
  if (!Number.isFinite(share) || share < 0 || share > 1) throw new RangeError("Not a share from 0 to 1.");
  if (share === 1) return "100%";
  if (share === 0) return "0%";
  const tenths = Math.max(1, Math.floor(share * 1000 + 1e-9));
  return `${(Math.min(tenths, 999) / 10).toFixed(1)}%`;
}

/** I5: a file size, rounded to the nearest unit: "512 bytes", "6 KB", "5.3 MB". */
export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${formatIndianNumber(bytes)} ${bytes === 1 ? "byte" : "bytes"}`;
  const kb = Math.round(bytes / 1024);
  if (kb < 1024) return `${formatIndianNumber(kb)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
