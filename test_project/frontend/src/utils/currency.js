export const formatCurrency = (amount) => {
  const isNegative = amount < 0;
  const absAmount = Math.abs(amount);

  return (isNegative ? '-' : '') + '¥' + absAmount.toLocaleString('ja-JP');
};

export const formatDate = (dateString) => {
  const date = new Date(dateString);
  return `${date.getFullYear()}/${String(date.getMonth() + 1).padStart(2, '0')}/${String(date.getDate()).padStart(2, '0')}`;
};
