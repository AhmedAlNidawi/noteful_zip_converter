# Noteful zip converter

Noteful on iPad can import a zip with all its folders in place, but only if Noteful made that zip. A normal zip won't import, so you end up creating every folder and adding every PDF by hand.

This converts any zip, rar or folder of PDFs into one Noteful can import. It also turns zips shared from Noteful back into normal ones.

## Use it in your browser

**https://AhmedAlNidawi.github.io/noteful_zip_converter/**

Works on an iPad, a phone or a computer, with nothing to install. Choose your zip, press Save zip, then import it into Noteful.

Your files are never uploaded. The page does all the work on your own device.

## Use it on your computer

You need [Python](https://www.python.org/downloads/) 3.8 or newer. There's nothing else to install.

1. Download `noteful_zip.pyw` and double-click it.
2. Paste the path of your zip, rar or folder, or choose it.
3. Press the button. The new zip is saved next to the original.
4. Send it to your iPad and import it into Noteful.

It looks at the file to work out which way to convert:

| You give it | You get |
|---|---|
| `Course.zip`, `Course.rar`, `Course.7z` or a folder | `Course Noteful.zip`, ready to import |
| A zip shared from Noteful | `Course from Noteful.zip`, a normal zip |

When you share from Noteful, choose PDF as the format.

To use it without the window:

```
python noteful_zip.pyw --text "C:\path\to\Course.zip"
```

## Good to know

- Your original file is never changed, and nothing leaves your device.
- Folders are kept. A zip or rar inside your zip becomes its own folder.
- Only PDFs go in. Anything else is left out and listed, along with damaged PDFs.
- Files with a password won't open. Extract them first and choose the folder.
- The browser version opens zips and rars, but not 7z files, and the finished zip has to be under 4 GB.
- On your computer, rar and 7z files need WinRAR, 7-Zip or the unpacker built into Windows. It uses whichever you have.
- On Linux you may need to install `python3-tk`, plus `unrar`, `7z` or `bsdtar` for rar files.

## How it works

A Noteful zip is a set of ordinary PDFs plus an `archive.json` that lists every folder and file. Each item has an ID and points to the folder it belongs in:

```json
{
  "id": "1F0C9A7E4B2D4C6F8E3A5D7B9C1E2F40",
  "parentId": "7D5B3A1C9E8F4D2BA6C40E1F3B5D7A92",
  "name": "Student 1",
  "isDrawing": true,
  "subtype": 0,
  "relativePath": "/Physics 101/Class 1/Student 1.pdf"
}
```

The converter writes that file for you. Going the other way, it leaves it out.

## Limits

- The format comes from looking at an export from Noteful 1.5.3 (package format 1.22). An update to Noteful could break it.
- It has only been tested with one Noteful library so far. If your folders don't show up after importing, please open an issue and include your Noteful version.

## Credits

The browser version reads rar files with [node-unrar-js](https://github.com/YuJianrong/node-unrar.js) (MIT), which contains the UnRAR library by Alexander Roshal. The licence notes are at the top of `unrar.js`.

This is an unofficial project. It isn't made or supported by Noteful.
