import { useState, useEffect } from 'react';
import Header from './components/Header';
import SummaryCards from './components/SummaryCards';
import CategoryChart from './components/CategoryChart';
import MonthlyTrendChart from './components/MonthlyTrendChart';
import FilterBar from './components/FilterBar';
import TransactionList from './components/TransactionList';
import TransactionForm from './components/TransactionForm';
import { useTransactions } from './hooks/useTransactions';
import { useCategories } from './hooks/useCategories';

function App() {
  const today = new Date();
  const [selectedYear, setSelectedYear] = useState(today.getFullYear());
  const [selectedMonth, setSelectedMonth] = useState(today.getMonth() + 1);
  const [selectedCategory, setSelectedCategory] = useState('');
  const [selectedType, setSelectedType] = useState('');
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [editingTransaction, setEditingTransaction] = useState(null);
  const [deleteConfirm, setDeleteConfirm] = useState(null);

  const {
    transactions,
    loading,
    summary,
    categorySummary,
    trend,
    fetchTransactions,
    createTransaction,
    updateTransaction,
    deleteTransaction
  } = useTransactions(selectedYear, selectedMonth);

  const {
    categories,
    getIncomeCategories,
    getExpenseCategories
  } = useCategories();

  const handleMonthChange = (year, month) => {
    setSelectedYear(year);
    setSelectedMonth(month);
  };

  const handleCategoryChange = (categoryId) => {
    setSelectedCategory(categoryId);
    fetchTransactions({
      category_id: categoryId || undefined,
      type: selectedType || undefined
    });
  };

  const handleTypeChange = (type) => {
    setSelectedType(type);
    fetchTransactions({
      category_id: selectedCategory || undefined,
      type: type || undefined
    });
  };

  const handleCreateTransaction = async (data) => {
    await createTransaction(data);
    fetchTransactions();
  };

  const handleUpdateTransaction = async (data) => {
    await updateTransaction(editingTransaction.id, data);
    setEditingTransaction(null);
    fetchTransactions();
  };

  const handleDeleteTransaction = async () => {
    if (deleteConfirm) {
      await deleteTransaction(deleteConfirm.id);
      setDeleteConfirm(null);
      fetchTransactions();
    }
  };

  const handleEdit = (transaction) => {
    setEditingTransaction(transaction);
    setIsFormOpen(true);
  };

  const handleDeleteClick = (transaction) => {
    setDeleteConfirm(transaction);
  };

  const handleSubmit = async (data) => {
    if (editingTransaction) {
      await handleUpdateTransaction(data);
    } else {
      await handleCreateTransaction(data);
    }
  };

  return (
    <div className="min-h-screen bg-gray-100">
      <Header
        selectedYear={selectedYear}
        selectedMonth={selectedMonth}
        onMonthChange={handleMonthChange}
      />

      <main className="max-w-6xl mx-auto p-4">
        <SummaryCards summary={summary} />

        <div className="grid grid-cols-2 gap-4 mb-6">
          <CategoryChart categorySummary={categorySummary} />
          <MonthlyTrendChart trend={trend} />
        </div>

        <div className="flex justify-between items-center mb-4">
          <h2 className="text-xl font-bold">収支一覧</h2>
          <button
            onClick={() => {
              setEditingTransaction(null);
              setIsFormOpen(true);
            }}
            className="px-4 py-2 bg-blue-600 text-white rounded hover:bg-blue-700"
          >
            + 新規登録
          </button>
        </div>

        <FilterBar
          selectedCategory={selectedCategory}
          onCategoryChange={handleCategoryChange}
          selectedType={selectedType}
          onTypeChange={handleTypeChange}
          incomeCategories={getIncomeCategories()}
          expenseCategories={getExpenseCategories()}
        />

        {loading ? (
          <div className="text-center py-8 text-gray-500">読み込み中...</div>
        ) : (
          <TransactionList
            transactions={transactions}
            categories={categories}
            onEdit={handleEdit}
            onDelete={handleDeleteClick}
          />
        )}
      </main>

      <TransactionForm
        isOpen={isFormOpen}
        onClose={() => {
          setIsFormOpen(false);
          setEditingTransaction(null);
        }}
        onSubmit={handleSubmit}
        categories={categories}
        initialData={editingTransaction}
      />

      {deleteConfirm && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50">
          <div className="bg-white rounded-lg p-6 w-full max-w-sm">
            <h3 className="text-lg font-bold mb-4">削除を確認しますか？</h3>
            <p className="text-gray-600 mb-4">この収支を削除します。</p>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setDeleteConfirm(null)}
                className="px-4 py-2 text-gray-600 hover:text-gray-800"
              >
                キャンセル
              </button>
              <button
                onClick={handleDeleteTransaction}
                className="px-4 py-2 bg-red-600 text-white rounded hover:bg-red-700"
              >
                削除
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default App;
