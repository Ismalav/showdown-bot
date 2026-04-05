import fs from "node:fs";

export class StateStore {
  constructor(private readonly filePath: string) {}

  ensureFile() {
    if (!fs.existsSync(this.filePath)) {
      fs.writeFileSync(
        this.filePath,
        JSON.stringify({ createdAt: new Date().toISOString() }, null, 2),
        "utf8",
      );
    }
  }

  write(payload: unknown) {
    fs.writeFileSync(this.filePath, JSON.stringify(payload, null, 2), "utf8");
  }

  read<T>() {
    this.ensureFile();
    return JSON.parse(fs.readFileSync(this.filePath, "utf8")) as T;
  }
}
