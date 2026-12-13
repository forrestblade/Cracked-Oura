import type { AdvisorThought } from './api';

// The analyst's one tool, as backend/src/llm.py names it (SQL_TOOL).
export const SQL_TOOL = 'sql_query';

// Every SQL statement the analyst ran, in order. Kept free of React and of
// the @/ alias so `node --test` can load it (frontend/tests/thoughts.test.mjs).
export function sqlQueries(thoughts: AdvisorThought[]): string[] {
    const queries: string[] = [];
    for (const t of thoughts) {
        if (t.type !== 'tool_call' || t.tool !== SQL_TOOL) continue;
        const query = t.params && typeof t.params === 'object' ? t.params.query : undefined;
        if (query) queries.push(query);
    }
    return queries;
}
