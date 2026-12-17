import { tr } from './i18n.ts'
export function clipboardFiles(data: DataTransfer): File[] {
  const files = Array.from(data.files)
  if (files.length) return files
  return Array.from(data.items)
    .map((item) => item.getAsFile())
    .filter((file): file is File => file !== null)
}

export async function captureCanvas(canvas: HTMLCanvasElement, type = 'image/png') {
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(Error(tr('Не удалось сохранить кадр')))), type, 0.88),
  )
}

export async function storyboardImage(file: File): Promise<Blob> {
  const image = new Image()
  const url = URL.createObjectURL(file)
  try {
    image.src = url
    await image.decode()
    if (/\.(png|jpe?g|webp)$/i.test(file.name) && /^image\/(png|jpeg|webp)$/i.test(file.type))
      return file
    const canvas = document.createElement('canvas')
    canvas.width = image.naturalWidth
    canvas.height = image.naturalHeight
    canvas.getContext('2d')!.drawImage(image, 0, 0)
    return await captureCanvas(canvas)
  } catch {
    throw Error(tr('Не удалось прочитать изображение «') + file.name + '».')
  } finally {
    URL.revokeObjectURL(url)
  }
}

export async function storyboardImageFile(file: File): Promise<File> {
  const image = await storyboardImage(file)
  return image instanceof File ? image : new File([image], tr('Из буфера.png'), { type: image.type })
}
