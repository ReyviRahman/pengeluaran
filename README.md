# Belajar AI Telegram Bot

Project ini menerima pesan masuk dari Telegram Bot menggunakan webhook, lalu membalasnya menggunakan Google Gemini. 

## Persiapan

1. Copy file `.env.example` menjadi `.env`:

   ```bash
   cp .env.example .env
   ```

2. Isi file `.env` dengan nilai yang sesuai:

   ```env
   TELEGRAM_BOT_TOKEN=token_dari_botfather
   WEBHOOK_URL=https://domain-anda.com
   WEBHOOK_SECRET=secret_acak_untuk_webhook
   GEMINI_API_KEY=api_key_dari_google_ai_studio
   GEMINI_MODEL=gemini-1.5-flash
   GOOGLE_SHEET_ID=id_dari_google_sheet
   ```

   - `TELEGRAM_BOT_TOKEN`: token yang diberikan BotFather.
   - `WEBHOOK_URL`: URL publik aplikasi ini. **Jangan tambahkan `/webhook`** di akhir, karena kode akan menambahkannya otomatis.
   - `WEBHOOK_SECRET`: string acak untuk memvalidasi request dari Telegram (opsional tapi direkomendasikan).
   - `GEMINI_API_KEY`: API key dari [Google AI Studio](https://aistudio.google.com/app/apikey).
   - `GEMINI_MODEL`: model Gemini yang digunakan, default `gemini-1.5-flash`.
   - `GOOGLE_SHEET_ID`: ID spreadsheet Google Sheets yang berisi data pengeluaran.
   - `GOOGLE_SHEET_NAME`: Nama worksheet/tab yang aktif, misalnya `Juli 2026`. Opsional; kosongkan untuk menggunakan worksheet pertama.
   - `DATABASE_URL`: URL koneksi PostgreSQL untuk menyimpan riwayat percakapan. Default: `postgresql://postgres:postgres@db:5432/aipengeluaran`.
   - `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`: Konfigurasi PostgreSQL saat dijalankan dengan Docker Compose.

## Konfigurasi Google Sheets

1. Pastikan file `credentials.json` untuk service account sudah berada di root proyek. File ini sudah di-ignore Git, jangan di-commit.

2. Buka file `credentials.json` dan catat nilai `client_email`.

3. Di Google Sheets, bagikan spreadsheet ke email service account tersebut dengan peran **Editor**. Bot perlu izin menulis untuk mencatat pengeluaran baru.

4. Pastikan spreadsheet memiliki kolom berikut di baris pertama:

   | Tgl | Keterangan | Pengeluaran |
   |-----|------------|-------------|

   Kolom `Tgl` bisa menggunakan format `YYYY-MM-DD`, `DD/MM/YYYY`, atau format Indonesia seperti `29 Juni 2026`.

## Fitur Chat

Bot ini bisa membaca dan menulis data pengeluaran melalui chat Telegram.

### Mencatat pengeluaran baru

Kirim pesan seperti:

- `es krim 8k` → mencatat pengeluaran "es krim" sebesar 8000 untuk hari ini.
- `bensin 50k` → mencatat "bensin" sebesar 50000 untuk hari ini.
- `es krim 10k 30 juni` → mencatat "es krim" sebesar 10000 untuk tanggal 30 Juni tahun berjalan.

Bot akan menyimpan data ke kolom `Tgl`, `Keterangan`, dan `Pengeluaran` di Google Sheets.

### Menanyakan pengeluaran

- `pengeluaran hari ini berapa?`
- `total pengeluaran minggu ini`
- `daftar pengeluaran untuk makanan`

### Total pengeluaran keseluruhan

- `total pengeluaran berapa?`

Bot akan membaca nilai dari cell `E2` di spreadsheet.

### Agregasi pengeluaran per tanggal

- `pengeluaran paling banyak di tanggal berapa?`
- `tanggal paling sedikit pengeluarannya?`
- `total pengeluaran per tanggal`

Bot akan menghitung total pengeluaran per tanggal di sisi server sehingga hasilnya lebih akurat daripada membiarkan AI menjumlahkan sendiri.

### Menghapus pengeluaran

- `hapus es krim 8k` → menghapus pengeluaran "es krim" sebesar 8000 jika hanya ada satu data yang cocok.
- `hapus pengeluaran bensin` → menghapus data dengan keterangan mengandung "bensin".
- `hapus data tanggal 2026-06-29` → menghapus pengeluaran pada tanggal tertentu.

Jika ada beberapa data yang cocok, bot akan menampilkan daftarnya dan meminta kriteria yang lebih spesifik.

## Memory Percakapan

Bot menyimpan riwayat percakapan per `chat_id` ke PostgreSQL. Dengan memory ini, bot dapat mengingat konteks pesan-pesan sebelumnya dalam satu chat, misalnya:

- User: `pengeluaran hari ini berapa?`
- Bot: `Total pengeluaran hari ini Rp 50.000.`
- User: `yang minggu lalu?`
- Bot: (memahami bahwa user masih menanyakan pengeluaran)

Riwayat disimpan hingga 20 pesan terakhir per chat. Gambar yang dikirim user tidak disimpan di database, hanya teks yang diingat.

## Menjalankan Aplikasi

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

Pada saat startup, aplikasi akan otomatis mendaftarkan webhook ke Telegram.

## Menjalankan dengan Docker

1. Pastikan Docker dan Docker Compose sudah terinstall.

2. Copy `.env.example` ke `.env` dan isi semua nilai yang diperlukan:

   ```bash
   cp .env.example .env
   ```

3. Jalankan stack (termasuk service PostgreSQL):

   ```bash
   docker compose up -d
   ```

   Docker Compose akan menjalankan dua service: `db` (PostgreSQL) dan `app`.
   Service `app` menunggu database ready melalui healthcheck sebelum di-start.
   Port PostgreSQL internal tetap `5432`. Ke host/server, database di-expose lewat `POSTGRES_PORT` (default `5433`) agar bisa diakses dari pgAdmin lokal tanpa bentrok dengan PostgreSQL lain.

4. Cek health check:

   ```bash
   curl http://localhost:8000/
   ```

5. Untuk melihat log:

   ```bash
   docker compose logs -f app
   ```

6. Untuk menghentikan:

   ```bash
   docker compose down
   ```

## Menghubungkan pgAdmin4 Lokal ke Database

Jika kamu sudah menginstall pgAdmin4 di komputer, ikuti langkah berikut:

1. Pastikan container PostgreSQL berjalan:

   ```bash
   docker compose ps
   ```

2. Buka pgAdmin4 di komputermu.

3. Klik kanan **Servers → Register → Server**.

4. Isi tab **General**:
   - Name: `Belajar AI DB`

5. Isi tab **Connection**:
   - Host name/address: `localhost`
   - Port: `5433` (atau nilai `POSTGRES_PORT` di `.env`)
   - Maintenance database: `aipengeluaran`
   - Username: `postgres` (atau nilai `POSTGRES_USER` di `.env`)
   - Password: `postgres` (atau nilai `POSTGRES_PASSWORD` di `.env`)

6. Klik **Save**. Database `aipengeluaran` akan muncul di bawah server, dengan tabel `messages` di schema `public`.

## Menghubungkan pgAdmin4 Lokal ke Database Deploy

Untuk opsi paling gampang, expose PostgreSQL dari server deploy dengan mapping:

```text
server_public_ip:5433 -> db_container:5432
```

Project ini sudah siap dengan konfigurasi berikut:

```env
DATABASE_URL=postgresql://postgres:password_kuat@db:5432/aipengeluaran
POSTGRES_USER=postgres
POSTGRES_PASSWORD=password_kuat
POSTGRES_DB=aipengeluaran
POSTGRES_PORT=5433
```

Di Coolify, set environment variable yang sama. Pastikan `POSTGRES_PASSWORD` diganti dengan password kuat.

Di pgAdmin lokal, register server dengan:

- Host name/address: IP server atau domain server
- Port: `5433`
- Maintenance database: `aipengeluaran`
- Username: nilai `POSTGRES_USER`
- Password: nilai `POSTGRES_PASSWORD`

Catatan keamanan: cara ini membuka database ke jaringan luar. Batasi firewall/security group agar port `5433` hanya bisa diakses dari IP publik kamu jika memungkinkan.

## Endpoint

- `GET /` — health check.
- `POST /webhook` — menerima update dari Telegram.

## Uji Coba

Kirim pesan ke bot Telegram kamu, lalu periksa log console. Pesan yang masuk akan tercatat dengan informasi:

- `update_id`
- `chat_id`
- `user_id`
- `username`
- `text`
- timestamp

## Catatan Keamanan

- Jangan commit file `.env` ke repository.
- `WEBHOOK_SECRET` bersifat opsional tapi sangat direkomendasikan untuk mencegah request palsu ke endpoint webhook.


## Pemrosesan pesan di production

Webhook menyimpan pesan di tabel PostgreSQL `telegram_updates` sebelum mengembalikan HTTP 200. Saat startup aplikasi membuat tabel antrean dan `expense_operations` lewat koneksi database yang sama dengan riwayat chat. Worker memproses antrean bersama satu per satu agar operasi di worksheet tidak saling mendahului. Pada pencatatan pertama, bot menambahkan kolom `ID Transaksi` setelah kolom terakhir yang terpakai. Pertahankan kolom ini agar worker bisa memeriksa hasil tulis setelah koneksi terputus.

Balasan yang siap dikirim tersimpan di kolom `reply`. Jika koneksi gagal dibuka atau Telegram mengembalikan HTTP 429, worker mencoba mengirim balasan tersebut lagi. Status `delivery_unknown` berarti Telegram mungkin sudah menerima pesan. Worker menghentikan percobaan pengiriman untuk pesan itu agar pengguna tidak mendapat balasan ganda. Status `failed` berarti Telegram menolak pengiriman. Gunakan `update_id` untuk mencocokkan log dan melihat status pesan.

Tes integrasi antrean menggunakan `TEST_DATABASE_URL` yang menunjuk ke PostgreSQL khusus pengujian. Jalankan `uv run pytest` untuk menjalankan rangkaian tes. Tes antrean membuat dan membersihkan skema sementara.
