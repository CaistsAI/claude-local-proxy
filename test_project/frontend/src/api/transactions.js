import apiClient from './client';

export const getTransactions = (params = {}) => {
  return apiClient.get('/api/transactions', { params });
};

export const createTransaction = (data) => {
  return apiClient.post('/api/transactions', data);
};

export const getTransaction = (id) => {
  return apiClient.get(`/api/transactions/${id}`);
};

export const updateTransaction = (id, data) => {
  return apiClient.put(`/api/transactions/${id}`, data);
};

export const deleteTransaction = (id) => {
  return apiClient.delete(`/api/transactions/${id}`);
};

export const getMonthlySummary = (year, month) => {
  return apiClient.get('/api/transactions/summary/monthly', {
    params: { year, month }
  });
};

export const getCategorySummary = (year, month) => {
  return apiClient.get('/api/transactions/summary/category', {
    params: { year, month }
  });
};

export const getMonthlyTrend = (year, month) => {
  return apiClient.get('/api/transactions/summary/trend', {
    params: { year, month }
  });
};
