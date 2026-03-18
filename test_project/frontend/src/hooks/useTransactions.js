import { useState, useEffect } from 'react';
import {
  getTransactions,
  createTransaction as apiCreateTransaction,
  updateTransaction as apiUpdateTransaction,
  deleteTransaction as apiDeleteTransaction,
  getMonthlySummary,
  getCategorySummary,
  getMonthlyTrend
} from '../api/transactions';

export const useTransactions = (selectedYear, selectedMonth) => {
  const [transactions, setTransactions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [summary, setSummary] = useState(null);
  const [categorySummary, setCategorySummary] = useState(null);
  const [trend, setTrend] = useState(null);

  const fetchTransactions = async (filters = {}) => {
    try {
      setLoading(true);
      const params = {
        year: selectedYear,
        month: selectedMonth,
        ...filters
      };
      const response = await getTransactions(params);
      setTransactions(response.data);
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const fetchSummary = async () => {
    try {
      const [summaryRes, catSummaryRes, trendRes] = await Promise.all([
        getMonthlySummary(selectedYear, selectedMonth),
        getCategorySummary(selectedYear, selectedMonth),
        getMonthlyTrend(selectedYear, selectedMonth)
      ]);
      setSummary(summaryRes.data);
      setCategorySummary(catSummaryRes.data);
      setTrend(trendRes.data);
    } catch (err) {
      console.error('Error fetching summaries:', err);
    }
  };

  useEffect(() => {
    fetchTransactions();
    fetchSummary();
  }, [selectedYear, selectedMonth]);

  const createTransaction = async (data) => {
    const response = await apiCreateTransaction(data);
    setTransactions(prev => [response.data, ...prev]);
    return response.data;
  };

  const updateTransaction = async (id, data) => {
    const response = await apiUpdateTransaction(id, data);
    setTransactions(prev =>
      prev.map(t => (t.id === id ? response.data : t))
    );
    return response.data;
  };

  const deleteTransaction = async (id) => {
    await apiDeleteTransaction(id);
    setTransactions(prev => prev.filter(t => t.id !== id));
  };

  return {
    transactions,
    loading,
    error,
    summary,
    categorySummary,
    trend,
    fetchTransactions,
    fetchSummary,
    createTransaction,
    updateTransaction,
    deleteTransaction
  };
};
