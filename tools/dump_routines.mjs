// Prints Run Lab's stretch + workout routines as JSON, read straight from the page data files,
// so tools/garmin_workouts.py always converts exactly what the Stretches and Workouts tabs show.
// Usage: node --no-warnings tools/dump_routines.mjs
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const lib = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "web", "js", "lib");
const load = (f) => import(pathToFileURL(path.join(lib, f)).href);

const st = await load("stretches-data.js");
const wk = await load("workouts-data.js");

process.stdout.write(JSON.stringify({
  stretch: { routine: st.ROUTINE, seconds: st.routineSeconds() },
  circuit: wk.CIRCUIT,
  routines: wk.ROUTINES.map((r) => ({ ...r, seconds: wk.routineSecs(r) })),
}));
