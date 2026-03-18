import { useState, useEffect } from 'react';
import { getCategories } from '../api/categories';

export const useCategories = () => {
  const [categories, setCategories] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchCategories();
  }, []);

  const fetchCategories = async () => {
    try {
      setLoading(true);
      const response = await getCategories();
      setCategories(response.data);
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const getIncomeCategories = () => {
    return categories.filter(cat => cat.type === 'income');
  };

  const getExpenseCategories = () => {
    return categories.filter(cat => cat.type === 'expense');
  };

  const getCategoryById = (id) => {
    return categories.find(cat => cat.id === id);
  };

  return {
    categories,
    loading,
    error,
    fetchCategories,
    getIncomeCategories,
    getExpenseCategories,
    getCategoryById
  };
};
