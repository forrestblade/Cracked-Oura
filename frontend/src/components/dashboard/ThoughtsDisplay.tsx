import { useState } from "react";
import { ChevronDown, ChevronRight, Terminal, Database } from "lucide-react";
import { cn } from "@/lib/utils";
import type { AdvisorThought } from "@/lib/api";
import { sqlHeading, sqlRuns } from "@/lib/thoughts";

export function ThoughtsDisplay({ thoughts }: { thoughts: AdvisorThought[] }) {
    const [isOpen, setIsOpen] = useState(false);

    const runs = sqlRuns(thoughts);

    return (
        <div className="w-full max-w-2xl bg-card border rounded-lg overflow-hidden text-sm mt-3">
            {/* SQL Query Preview: every query the analyst asked for, always visible */}
            {runs.length > 0 && (
                <div className="bg-muted/30 p-3 border-b font-mono text-xs">
                    <div className="flex items-center gap-2 text-muted-foreground mb-2">
                        <Database className="h-3 w-3" />
                        <span className="font-semibold">
                            {sqlHeading(runs)}
                        </span>
                    </div>
                    <div className="space-y-2">
                        {runs.map((run, i) => (
                            <div key={i} className="bg-background p-2 rounded border">
                                <div className={cn(
                                    "overflow-x-auto whitespace-pre-wrap",
                                    run.ok ? "text-blue-500 dark:text-blue-400" : "text-muted-foreground line-through"
                                )}>
                                    {run.query}
                                </div>
                                {!run.ok && (
                                    <div className="mt-1 text-red-600 dark:text-red-400 whitespace-pre-wrap">
                                        Not run{run.error ? `: ${run.error}` : ""}
                                    </div>
                                )}
                            </div>
                        ))}
                    </div>
                </div>
            )}

            {/* Collapsible Internal Monologue */}
            <div>
                <button
                    onClick={() => setIsOpen(!isOpen)}
                    className="w-full flex items-center justify-between p-2 px-3 bg-muted/10 hover:bg-muted/30 transition-colors text-xs text-muted-foreground"
                >
                    <span className="flex items-center gap-2">
                        <Terminal className="h-3 w-3" />
                        Internal Monologue & Debug Info
                    </span>
                    {isOpen ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                </button>

                {isOpen && (
                    <div className="p-3 bg-muted/10 space-y-3 border-t">
                        {thoughts.map((step, i) => (
                            <ThoughtStep key={i} step={step} />
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
}

function ThoughtStep({ step }: { step: AdvisorThought }) {
    const [isExpanded, setIsExpanded] = useState(false);
    const content = typeof step.content === 'string' ? step.content : JSON.stringify(step.content, null, 2);
    const isLong = content.split('\n').length > 10;

    return (
        <div className="text-xs">
            <div className="font-semibold text-foreground/80 flex items-center gap-2 mb-1">
                <span className="bg-primary/10 text-primary px-1.5 py-0.5 rounded text-[10px] uppercase tracking-wider">
                    Step {step.step}
                </span>
                {step.type}
            </div>
            <div className="font-mono bg-background p-2 rounded border text-muted-foreground whitespace-pre-wrap overflow-x-auto relative">
                <div className={cn(
                    "overflow-hidden transition-all",
                    !isExpanded && isLong ? "max-h-[150px] mask-linear-fade" : ""
                )}>
                    {content}
                </div>
                {isLong && (
                    <button
                        onClick={() => setIsExpanded(!isExpanded)}
                        className="mt-2 text-[10px] uppercase tracking-wider font-bold text-primary hover:underline flex items-center gap-1"
                    >
                        {isExpanded ? "Show Less" : "Show Full Output"}
                        {isExpanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                    </button>
                )}
            </div>
        </div>
    );
}
