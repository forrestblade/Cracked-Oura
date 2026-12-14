import {
    Chart as ChartJS,
    CategoryScale,
    LinearScale,
    BarElement,
    Title,
    Tooltip,
    Legend,
    type ChartOptions
} from 'chart.js';
import { Bar } from 'react-chartjs-2';
import { useTheme } from '@/components/theme-provider';
import { tickLabel, tooltipTitle } from '@/lib/chart-labels';

// Register ChartJS components
ChartJS.register(
    CategoryScale,
    LinearScale,
    BarElement,
    Title,
    Tooltip,
    Legend
);

interface BarChartCanvasProps {
    data: Record<string, unknown>[];
    dataKey: string;
    categoryKey?: string;
    color?: string;
}

export function BarChartCanvas({ data, dataKey, categoryKey = "name", color = "#8AB4F8" }: BarChartCanvasProps) {
    const { theme } = useTheme();
    const isDark = theme === 'dark';

    const chartData = {
        labels: data.map(d => d[categoryKey]),
        datasets: [
            {
                label: dataKey,
                data: data.map(d => d[dataKey]),
                backgroundColor: color,
                borderRadius: 4, // Rounded corners like Recharts radius={[4, 4, 0, 0]}
                borderSkipped: 'bottom' as const,
            },
        ],
    };

    const options: ChartOptions<'bar'> = {
        responsive: true,
        maintainAspectRatio: false,
        animation: {
            duration: 0 // Instant resize
        },
        plugins: {
            legend: {
                display: false,
            },
            tooltip: {
                enabled: true,
                backgroundColor: isDark ? '#1f2937' : '#ffffff',
                titleColor: isDark ? '#f3f4f6' : '#111827',
                bodyColor: isDark ? '#f3f4f6' : '#111827',
                borderColor: isDark ? '#374151' : '#e5e7eb',
                borderWidth: 1,
                callbacks: {
                    title: (tooltipItems) => tooltipTitle(tooltipItems[0]?.label ?? ''),
                },
            }
        },
        scales: {
            x: {
                grid: {
                    display: false,
                },
                ticks: {
                    color: isDark ? '#9ca3af' : '#6b7280',
                    font: {
                        size: 10
                    },
                    callback: function (val) {
                        const label = this.getLabelForValue(val as number);
                        return typeof label === 'string' ? tickLabel(label) : label;
                    }
                },
                border: {
                    display: false
                }
            },
            y: {
                position: 'left',
                grid: {
                    color: isDark ? '#374151' : '#e5e7eb',
                    drawTicks: false,
                },
                border: {
                    display: false
                },
                ticks: {
                    color: isDark ? '#9ca3af' : '#6b7280',
                    font: {
                        size: 10
                    }
                }
            }
        }
    };

    return (
        <div className="w-full h-full min-h-[150px]">
            <Bar data={chartData} options={options} />
        </div>
    );
}
