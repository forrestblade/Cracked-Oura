// The SQL preview reads what backend/src/llm.py sends. The fixture is the
// backend's real output for a scripted two-query chat (tests/test_llm_thoughts.py
// checks that), so a rename on either side fails one of the two tests.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { sqlQueries } from '../src/lib/thoughts.ts';

const fixture = JSON.parse(readFileSync(new URL('./fixtures/analyst-thoughts.json', import.meta.url), 'utf8'));

test('the SQL preview finds every query the backend reports', () => {
    assert.deepEqual(sqlQueries(fixture), [
        'SELECT day, score FROM sleep LIMIT 2',
        'SELECT COUNT(*) FROM sleep',
    ]);
});

test('results, errors and other tools are not shown as SQL', () => {
    assert.deepEqual(sqlQueries([
        { step: 1, type: 'tool_result', content: 'SELECT 1' },
        { step: 2, type: 'tool_call', tool: 'other', params: { query: 'SELECT 2' } },
        { step: 3, type: 'tool_call', tool: 'sql_query', params: 'SELECT 3' },
        { step: 99, type: 'error', content: 'boom' },
    ]), []);
});
