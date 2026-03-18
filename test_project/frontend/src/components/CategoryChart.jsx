import { Pie } from 'react-chartjs-2';
import { Chart as ChartJS, ArcElement, Tooltip, Legend } from 'chart.js';

ChartJS.register(ArcElement, Tooltip, Legend);

const COLORS = [
  '#FF6384', '#36A2EB', '#FFCE56', '#4BC0C0', '#9966FF',
  '#FF9F40', '#FF6384', '#C9CBCF', '#4BC0C0', '#9966FF', '#FF9F40'
];

export default function CategoryChart({ categorySummary }) {
  if (!categorySummary || Object.keys(categorySummary).length === 0) {
    return (
      <div className="bg-white p-6 rounded-lg shadow">
        <h3 className="text-lg font-semibold mb-4">カテゴリ別支出</h3>
        <p className="text-gray-500 text-center py-8">データがありません</p>
      </div>
    );
  }

  const labels = Object.keys(categorySummary);
  const data = Object.values(categorySummary);

  const chartData = {
    labels,
    datasets: [
      {
        label: '支出',
        data,
        backgroundColor: COLORS.slice(0, labels.length),
        borderWidth: 1,
      },
    ],
  };

  const options = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: {
        position: 'right',
        labels: {
          font: { family: 'Noto Sans JP' }
        }
      },
      tooltip: {
        callbacks: {
          label: (context) => `¥${context.parsed.toLocaleString('ja-JP')}`
        }
      }
    }
  };

  return (
    <div className="bg-white p-6 rounded-lg shadow">
      <h3 className="text-lg font-semibold mb-4">カテゴリ別支出</h3>
      <div className="h-64">
        <Pie data={chartData} options={options} />
      </div>
    </div>
  );
}
