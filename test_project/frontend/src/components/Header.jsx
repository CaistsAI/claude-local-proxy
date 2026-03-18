export default function Header({ selectedYear, selectedMonth, onMonthChange }) {
  const currentYear = new Date().getFullYear();
  const currentMonth = new Date().getMonth() + 1;

  const handleYearChange = (e) => {
    onMonthChange(Number(e.target.value), selectedMonth);
  };

  const handleMonthChangeHandler = (e) => {
    onMonthChange(selectedYear, Number(e.target.value));
  };

  return (
    <header className="bg-blue-600 text-white p-4">
      <div className="max-w-6xl mx-auto flex justify-between items-center">
        <h1 className="text-2xl font-bold">Kakeibo - 家計簿</h1>
        <div className="flex gap-2">
          <select
            value={selectedYear}
            onChange={handleYearChange}
            className="px-3 py-2 rounded text-white bg-blue-700 border border-blue-500"
          >
            {Array.from({ length: 10 }, (_, i) => currentYear - 5 + i).map(year => (
              <option key={year} value={year}>{year}年</option>
            ))}
          </select>
          <select
            value={selectedMonth}
            onChange={handleMonthChangeHandler}
            className="px-3 py-2 rounded text-white bg-blue-700 border border-blue-500"
          >
            {Array.from({ length: 12 }, (_, i) => i + 1).map(month => (
              <option key={month} value={month}>{month}月</option>
            ))}
          </select>
        </div>
      </div>
    </header>
  );
}
