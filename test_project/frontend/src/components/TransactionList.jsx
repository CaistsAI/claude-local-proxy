import { formatCurrency, formatDate } from '../utils/currency';

export default function TransactionList({ transactions, categories, onEdit, onDelete }) {
  if (transactions.length === 0) {
    return (
      <div className="bg-white p-6 rounded-lg shadow text-center text-gray-500">
        収支データがありません
      </div>
    );
  }

  const getCategoryName = (categoryId) => {
    const cat = categories.find(c => c.id === categoryId);
    return cat ? cat.name : '-';
  };

  const getCategoryType = (categoryId) => {
    const cat = categories.find(c => c.id === categoryId);
    return cat ? cat.type : '';
  };

  return (
    <div className="bg-white rounded-lg shadow overflow-hidden">
      <table className="min-w-full divide-y divide-gray-200">
        <thead className="bg-gray-50">
          <tr>
            <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">日付</th>
            <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">カテゴリ</th>
            <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase">メモ</th>
            <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase">金額</th>
            <th className="px-6 py-3 text-center text-xs font-medium text-gray-500 uppercase">操作</th>
          </tr>
        </thead>
        <tbody className="bg-white divide-y divide-gray-200">
          {transactions.map((transaction) => {
            const isIncome = transaction.amount >= 0;
            return (
              <tr key={transaction.id} className="hover:bg-gray-50">
                <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900">
                  {formatDate(transaction.date)}
                </td>
                <td className="px-6 py-4 whitespace-nowrap text-sm">
                  <span className={`px-2 py-1 rounded ${isIncome ? 'bg-green-100 text-green-800' : 'bg-red-100 text-red-800'}`}>
                    {getCategoryName(transaction.category_id)}
                  </span>
                </td>
                <td className="px-6 py-4 text-sm text-gray-600">
                  {transaction.memo || '-'}
                </td>
                <td className={`px-6 py-4 whitespace-nowrap text-sm text-right font-medium ${isIncome ? 'text-green-600' : 'text-red-600'}`}>
                  {formatCurrency(transaction.amount)}
                </td>
                <td className="px-6 py-4 whitespace-nowrap text-center text-sm">
                  <button
                    onClick={() => onEdit(transaction)}
                    className="text-blue-600 hover:text-blue-900 mr-3"
                  >
                    編集
                  </button>
                  <button
                    onClick={() => onDelete(transaction)}
                    className="text-red-600 hover:text-red-900"
                  >
                    削除
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
