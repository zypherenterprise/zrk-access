import fs from "node:fs";
import path from "node:path";
import { PrismaClient } from "@prisma/client";

const envPath = path.resolve(process.cwd(), "..", ".env");
const text = fs.readFileSync(envPath, "utf8");
for (const line of text.split(/\r?\n/)) {
  const m = line.match(/^DATABASE_URL=(.*)$/);
  if (!m || process.env.DATABASE_URL) continue;
  process.env.DATABASE_URL = m[1].trim().replace(/^['"]|['"]$/g, "");
}

const prisma = new PrismaClient();
const row = await prisma.system_settings.findUnique({ where: { key: "brand_name" } });
const current = row?.value ?? "";
const old = new Set(["", "ZRK", "ZRK Access", "ZRK Access Access Control"]);
if (old.has(current)) {
  const now = new Date().toISOString().slice(0, 19).replace("T", " ");
  await prisma.system_settings.upsert({
    where: { key: "brand_name" },
    update: { value: "ZRK Access", updated_at: now },
    create: { key: "brand_name", value: "ZRK Access", updated_at: now },
  });
  console.log("updated");
} else {
  console.log("kept-custom");
}
await prisma.$disconnect();
