export const downloadFile = (file: File) => {
  const element = document.createElement('a');
  const objectUrl = URL.createObjectURL(file);
  element.href = objectUrl;
  element.download = file.name;
  document.body.appendChild(element);
  element.click();
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
    element.remove();
  }, 100);
};
