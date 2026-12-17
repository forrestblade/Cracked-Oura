import path from 'path';
import fs from 'fs';

export interface DevPythonOptions {
    /** backend/venv folder */
    venvRoot: string;
    platform?: NodeJS.Platform;
    env?: NodeJS.ProcessEnv;
    exists?: (p: string) => boolean;
}

/**
 * Python used to run the backend in dev mode. Same order as
 * backend/src/pyexe.py: CRACKED_OURA_PYTHON, then the venv's own
 * interpreter for this OS (Scripts\python.exe on Windows, bin/python
 * elsewhere) if it exists, then `python` (Windows) or `python3` on PATH.
 */
export function resolveDevPython({
    venvRoot,
    platform = process.platform,
    env = process.env,
    exists = fs.existsSync,
}: DevPythonOptions): string {
    const override = env.CRACKED_OURA_PYTHON;
    if (override) return override;
    const p = platform === 'win32' ? path.win32 : path.posix;
    const venvPython = platform === 'win32'
        ? p.join(venvRoot, 'Scripts', 'python.exe')
        : p.join(venvRoot, 'bin', 'python');
    if (exists(venvPython)) return venvPython;
    return platform === 'win32' ? 'python' : 'python3';
}
