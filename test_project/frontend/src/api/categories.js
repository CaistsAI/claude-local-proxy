import apiClient from './client';

export const getCategories = () => {
  return apiClient.get('/api/categories');
};
