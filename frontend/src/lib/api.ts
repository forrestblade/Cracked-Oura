const BASE_URL = 'http://localhost:8000';

// One step of the analyst's work as backend/src/llm.py reports it.
export interface AdvisorThought {
    step: number;
    type: string;
    tool?: string;
    params?: string | { query?: string };
    // tool_result only: false when the query was refused or failed
    ok?: boolean;
    content?: unknown;
}

export interface ChatMessage {
    role: 'user' | 'assistant';
    content: string;
    thoughts?: AdvisorThought[];
}

export const api = {
    // --- Manual import ---
    uploadZip: async (file: File) => {
        const formData = new FormData();
        formData.append('file', file);
        const res = await fetch(`${BASE_URL}/api/ingest/zip`, {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Upload failed');
        return data;
    },

    // --- Manual logging: tags & workouts ---
    createTag: async (tag: { tag_type_code: string; comment?: string; start_time: string; end_time?: string }) => {
        const res = await fetch(`${BASE_URL}/api/tags`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(tag)
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to save tag');
        return data;
    },

    getTags: async (startDate?: string, endDate?: string) => {
        const params = new URLSearchParams();
        if (startDate) params.append('start_date', startDate);
        if (endDate) params.append('end_date', endDate);
        const res = await fetch(`${BASE_URL}/api/tags?${params.toString()}`);
        if (!res.ok) throw new Error('Failed to fetch tags');
        return res.json();
    },

    deleteTag: async (id: string) => {
        const res = await fetch(`${BASE_URL}/api/tags/${id}`, { method: 'DELETE' });
        if (!res.ok) throw new Error('Failed to delete tag');
        return res.json();
    },

    createWorkout: async (w: { activity: string; start_time: string; end_time: string; intensity?: string; label?: string; distance?: number }) => {
        const res = await fetch(`${BASE_URL}/api/workouts`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(w)
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to save workout');
        return data;
    },

    getWorkouts: async (startDate?: string, endDate?: string) => {
        const params = new URLSearchParams();
        if (startDate) params.append('start_date', startDate);
        if (endDate) params.append('end_date', endDate);
        const res = await fetch(`${BASE_URL}/api/workouts?${params.toString()}`);
        if (!res.ok) throw new Error('Failed to fetch workouts');
        return res.json();
    },

    deleteWorkout: async (id: string) => {
        const res = await fetch(`${BASE_URL}/api/workouts/${id}`, { method: 'DELETE' });
        if (!res.ok) throw new Error('Failed to delete workout');
        return res.json();
    },

    // --- Dashboard Data ---
    getDailyData: async (date: string) => {
        const res = await fetch(`${BASE_URL}/api/days/${date}`);
        if (!res.ok) throw new Error('Failed to fetch daily data');
        return res.json();
    },

    getQuery: async (path: string, startDate?: string, endDate?: string) => {
        const params = new URLSearchParams({ path });
        if (startDate) params.append('start_date', startDate);
        if (endDate) params.append('end_date', endDate);

        const res = await fetch(`${BASE_URL}/api/query?${params.toString()}`);
        if (!res.ok) throw new Error('Failed to fetch query data');
        return res.json();
    },

    getSchema: async () => {
        const res = await fetch(`${BASE_URL}/api/schema`);
        if (!res.ok) throw new Error('Failed to fetch schema');
        return res.json();
    },

    getTrends: async (metric: string, startDate: string, endDate: string) => {
        return api.getQuery(metric, startDate, endDate);
    },

    // --- Claude OAuth (AI analyst) ---
    getClaudeStatus: async () => {
        const res = await fetch(`${BASE_URL}/api/claude/auth/status`);
        if (!res.ok) throw new Error('Failed to fetch Claude status');
        return res.json();
    },

    startClaudeAuth: async () => {
        const res = await fetch(`${BASE_URL}/api/claude/auth/start`, { method: 'POST' });
        if (!res.ok) throw new Error('Failed to start Claude auth');
        return res.json();
    },

    finishClaudeAuth: async (code: string) => {
        const res = await fetch(`${BASE_URL}/api/claude/auth/finish`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code })
        });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || 'Failed to finish Claude auth');
        }
        return res.json();
    },

    logoutClaude: async () => {
        const res = await fetch(`${BASE_URL}/api/claude/auth/logout`, { method: 'POST' });
        if (!res.ok) throw new Error('Failed to disconnect Claude');
        return res.json();
    },

    // --- Local BLE ring (ringlink) ---
    getRingStatus: async () => {
        const res = await fetch(`${BASE_URL}/api/ring/status`);
        if (!res.ok) throw new Error('Failed to fetch ring status');
        return res.json();
    },

    ringSyncNow: async () => {
        const res = await fetch(`${BASE_URL}/api/ring/sync`, { method: 'POST' });
        if (!res.ok) {
            let detail = 'Failed to start ring sync';
            try { detail = (await res.json())?.detail || detail; } catch { /* noop */ }
            throw new Error(detail);
        }
        return res.json();
    },

    // --- Layout ---
    getLayout: async () => {
        const res = await fetch(`${BASE_URL}/api/dashboard`);
        if (!res.ok) throw new Error('Failed to fetch layout');
        return res.json();
    },

    saveLayout: async (layout: unknown) => {
        const res = await fetch(`${BASE_URL}/api/dashboard`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(layout)
        });
        if (!res.ok) throw new Error('Failed to save layout');
        return res.json();
    },

    // --- Chat ---
    sendChatMessage: async (message: string, history: ChatMessage[], context?: unknown) => {
        const res = await fetch(`${BASE_URL}/api/advisor/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message, history, context })
        });
        if (!res.ok) throw new Error('Chat request failed');
        return res.json();
    }
};
