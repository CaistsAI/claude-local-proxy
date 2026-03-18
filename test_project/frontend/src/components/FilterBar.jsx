export default function FilterBar({
  selectedCategory,
  onCategoryChange,
  selectedType,
  onTypeChange,
  incomeCategories,
  expenseCategories
}) {
  return (
    <div className="flex gap-4 mb-4">
      <select
        value={selectedCategory}
        onChange={(e) => onCategoryChange(e.target.value)}
        className="px-3 py-2 rounded border border-gray-300"
      >
        <option value="">全てのカテゴリ</option>
        {expenseCategories.map(cat => (
          <option key={cat.id} value={cat.id}>{cat.name}</option>
        ))}
      </select>
      <select
        value={selectedType}
        onChange={(e) => onTypeChange(e.target.value)}
        className="px-3 py-2 rounded border border-gray-300"
      >
        <option value="">収入・支出全て</option>
        <option value="income">収入のみ</option>
        <option value="expense">支出のみ</option>
      </select>
    </div>
  );
}
