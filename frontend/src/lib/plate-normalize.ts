/** Pakistani plate match key. Mirrors vision/plate_recognition/normalize.py::normalize_plate. */
export function normalizePlate(raw: string): string {
  return (raw || "").trim().toUpperCase().replace(/[\s\-_.]+/g, "").replace(/[^A-Z0-9]/g, "");
}

const PLATE_FORMATS: { id: string; pattern: RegExp }[] = [
  { id: "pk_2to3l_3d", pattern: /^[A-Z]{2,3}[0-9]{3}$/ },
  { id: "pk_2to3l_4d", pattern: /^[A-Z]{2,3}[0-9]{4}$/ },
  { id: "pk_1l_4d", pattern: /^[A-Z][0-9]{4}$/ },
  { id: "pk_4l_3to4d", pattern: /^[A-Z]{4}[0-9]{3,4}$/ },
];

export function validatePlate(raw: string): { normalized: string; recognized: boolean; formatId: string } {
  const normalized = normalizePlate(raw);
  for (const fmt of PLATE_FORMATS) {
    if (fmt.pattern.test(normalized)) return { normalized, recognized: true, formatId: fmt.id };
  }
  return { normalized, recognized: false, formatId: "" };
}
