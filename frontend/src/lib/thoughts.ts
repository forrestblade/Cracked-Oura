import type { AdvisorThought } from './api';

// The analyst's one tool, as backend/src/llm.py names it (SQL_TOOL).
export const SQL_TOOL = 'sql_query';

export interface SqlRun {
    query: string;
    // False when the backend refused the query or SQLite failed on it, or
    // when no result came back for it.
    ok: boolean;
    // The backend's reason when ok is false and it gave one.
    error?: string;
}

function errorOf(content: unknown): string | undefined {
    if (typeof content !== 'string') return undefined;
    try {
        const parsed: unknown = JSON.parse(content);
        if (parsed && typeof parsed === 'object' && 'error' in parsed) {
            return String((parsed as { error: unknown }).error);
        }
    } catch {
        // not JSON (or cut off at 2000 characters): no reason to show
    }
    return undefined;
}

// Every SQL statement the analyst asked for, in order, with whether it ran.
// The backend puts each tool_result right after its tool_call. Kept free of
// React so the unit tests can load it (frontend/tests/thoughts.test.ts).
export function sqlRuns(thoughts: AdvisorThought[]): SqlRun[] {
    const runs: SqlRun[] = [];
    thoughts.forEach((t, i) => {
        if (t.type !== 'tool_call' || t.tool !== SQL_TOOL) return;
        const query = t.params && typeof t.params === 'object' ? t.params.query : undefined;
        if (!query) return;
        const result = thoughts[i + 1];
        if (!result || result.type !== 'tool_result') {
            runs.push({ query, ok: false });
        } else if (result.ok === false) {
            runs.push({ query, ok: false, error: errorOf(result.content) });
        } else {
            runs.push({ query, ok: true });
        }
    });
    return runs;
}

// The heading over the SQL preview: "Executed" only for queries that ran.
export function sqlHeading(runs: SqlRun[]): string {
    const ran = runs.filter((r) => r.ok).length;
    const notRun = runs.length - ran;
    if (notRun === 0) {
        return ran === 1 ? 'SQL Query Executed' : `${ran} SQL Queries Executed`;
    }
    if (ran === 0) {
        return notRun === 1 ? 'SQL Query Not Run' : `${notRun} SQL Queries Not Run`;
    }
    return `${ran} of ${runs.length} SQL Queries Executed`;
}
