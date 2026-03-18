import { formatCurrency } from '../utils/currency';

export default function SummaryCards({ summary }) {
  if (!summary) return null;

  return (
    <div className="grid grid-cols-3 gap-4 mb-6">
      <div className="bg-green-50 p-4 rounded-lg border border-green-200">
        <h3 className="text-gray-600 text-sm mb-1">収入</h3>
        <p className="text-2xl font-bold text-green-600">{formatCurrency(summary.income)}</p>
      </div>
      <div className="bg-red-50 p-4 rounded-lg border border-red-200">
        <h3 className="text-gray-600 text-sm mb-1">支出</h3>
        <p className="text-2xl font-bold text-red-600">{formatCurrency(summary.expense)}</p>
      </div>
      <div className="bg-blue-50 p-4 rounded-lg border border-blue-200">
        <h3 className="text-gray-600 text-sm mb-1">差額</h3>
        <p className={`text-2xl font-bold ${summary.balance >= 0 ? 'text-blue-600' : 'text-red-600'}`}>
          {formatCurrency(summary.balance)}
        </p>
      </div>
    </div>
  );
}
