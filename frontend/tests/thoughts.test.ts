// The SQL preview reads what backend/src/llm.py sends. The fixture is the
// backend's real output for a scripted three-query chat, one of them refused
// (tests/test_llm_thoughts.py checks that), so a rename on either side fails
// one of the two tests.
import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { sqlHeading, sqlRuns } from '@/lib/thoughts';

const fixture = JSON.parse(readFileSync(new URL('./fixtures/analyst-thoughts.json', import.meta.url), 'utf8'));

test('the SQL preview finds every query the backend reports, and which ran', () => {
    expect(sqlRuns(fixture)).toEqual([
        { query: 'SELECT day, score FROM sleep LIMIT 2', ok: true },
        { query: 'DELETE FROM sleep', ok: false, error: 'Only SELECT queries are allowed.' },
        { query: 'SELECT COUNT(*) FROM sleep', ok: true },
    ]);
});

test('results, errors and other tools are not shown as SQL', () => {
    expect(sqlRuns([
        { step: 1, type: 'tool_result', content: 'SELECT 1' },
        { step: 2, type: 'tool_call', tool: 'other', params: { query: 'SELECT 2' } },
        { step: 3, type: 'tool_call', tool: 'sql_query', params: 'SELECT 3' },
        { step: 99, type: 'error', content: 'boom' },
    ])).toEqual([]);
});

test('a query with no result after it is not called executed', () => {
    expect(sqlRuns([
        { step: 1, type: 'tool_call', tool: 'sql_query', params: { query: 'SELECT 1' } },
        { step: 99, type: 'error', content: 'boom' },
    ])).toEqual([{ query: 'SELECT 1', ok: false }]);
});

test('a result without ok (an older backend) counts as run', () => {
    expect(sqlRuns([
        { step: 1, type: 'tool_call', tool: 'sql_query', params: { query: 'SELECT 1' } },
        { step: 2, type: 'tool_result', content: '{"rows": []}' },
    ])).toEqual([{ query: 'SELECT 1', ok: true }]);
});

test('a failed result without an error field gives no reason, not "undefined"', () => {
    expect(sqlRuns([
        { step: 1, type: 'tool_call', tool: 'sql_query', params: { query: 'SELECT 1' } },
        { step: 2, type: 'tool_result', ok: false, content: '{"detail": "locked"}' },
    ])).toEqual([{ query: 'SELECT 1', ok: false, error: undefined }]);
});

test('the heading says Executed only for queries that ran', () => {
    const ok = { query: 'q', ok: true };
    const no = { query: 'q', ok: false };
    expect(sqlHeading([ok])).toBe('SQL Query Executed');
    expect(sqlHeading([ok, ok])).toBe('2 SQL Queries Executed');
    expect(sqlHeading([no])).toBe('SQL Query Not Run');
    expect(sqlHeading([no, no])).toBe('2 SQL Queries Not Run');
    expect(sqlHeading(sqlRuns(fixture))).toBe('2 of 3 SQL Queries Executed');
});
