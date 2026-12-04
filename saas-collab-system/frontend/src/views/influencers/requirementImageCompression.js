export const IMAGE_UPLOAD_LIMIT = 2 * 1024 * 1024;
export const IMAGE_INPUT_LIMIT = 10 * 1024 * 1024;
export const IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

export async function compressRequirementImage(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = reject;
      image.src = url;
    });
    const width = image.naturalWidth;
    const height = image.naturalHeight;
    if (!width || !height || width * height > 32_000_000) throw new Error('Unsupported image dimensions');
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d', { alpha: false });
    if (!context) throw new Error('Image compression unavailable');
    for (const edge of [2048, 1600, 1280, 960]) {
      const ratio = Math.min(1, edge / Math.max(width, height));
      canvas.width = Math.max(1, Math.round(width * ratio));
      canvas.height = Math.max(1, Math.round(height * ratio));
      context.fillStyle = 'white';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      for (const quality of [0.88, 0.76, 0.64]) {
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
        if (blob?.type === 'image/jpeg' && blob.size > 0 && blob.size <= IMAGE_UPLOAD_LIMIT) {
          return new File([blob], `${file.name.replace(/\.[^.]+$/, '') || 'screenshot'}.jpg`, { type: 'image/jpeg' });
        }
      }
    }
    throw new Error('Image exceeds upload limit after compression');
  } finally {
    URL.revokeObjectURL(url);
  }
}
