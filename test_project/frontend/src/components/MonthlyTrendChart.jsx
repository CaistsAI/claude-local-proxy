import { Bar } from 'react-chartjs-2';
import { Chart as ChartJS, CategoryScale, LinearScale, BarElement, Title, Tooltip, Legend } from 'chart.js';

ChartJS.register(CategoryScale, LinearScale, BarElement, Title, Tooltip, Legend);

export default function MonthlyTrendChart({ trend }) {
  if (!trend || trend.length === 0) {
    return (
      <div className="bg-white p-6 rounded-lg shadow">
        <h3 className="text-lg font-semibold mb-4">月別推移</h3>
        <p className="text-gray-500 text-center py-8">データがありません</p>
      </div>
    );
  }

  const labels = trend.map(t => `${t.year}/${String(t.month).padStart(2, '0')}`);
  const incomeData = trend.map(t => t.income);
  const expenseData = trend.map(t => t.expense);

  const chartData = {
    labels,
    datasets: [
      {
        label: '収入',
        data: incomeData,
        backgroundColor: 'rgba(34, 197, 94, 0.7)',
        borderColor: 'rgb(34, 197, 94)',
        borderWidth: 1,
      },
      {
        label: '支出',
        data: expenseData,
        backgroundColor: 'rgba(239, 68, 68, 0.7)',
        borderColor: 'rgb(239, 68, 68)',
        borderWidth: 1,
      },
    ],
  };

  const options = {
    responsive: true,
    maintainAspectRatio: false,
    scales: {
      y: {
        beginAtZero: true,
        ticks: {
          callback: (value) => '¥' + value.toLocaleString('ja-JP'),
          font: { family: 'Noto Sans JP' }
        }
      },
      x: {
        ticks: {
          font: { family: 'Noto Sans JP' }
        }
      }
    },
    plugins: {
      legend: {
        labels: {
          font: { family: 'Noto Sans JP' }
        }
      },
      tooltip: {
        callbacks: {
          label: (context) => `${context.dataset.label}: ¥${context.parsed.y.toLocaleString('ja-JP')}`
        }
      }
    }
  };

  return (
    <div className="bg-white p-6 rounded-lg shadow">
      <h3 className="text-lg font-semibold mb-4">月別推移</h3>
      <div className="h-64">
        <Bar data={chartData} options={options} />
      </div>
    </div>
  );
}
