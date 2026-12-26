import { spawnSync } from "node:child_process";

const startup = spawnSync("bash", ["scripts/run_saas_native.sh"], { stdio: "inherit" });
if (startup.error) throw startup.error;
process.exitCode = startup.status ?? 1;
