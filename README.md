# Müşavir Gündem

[![Windows sürümü](https://github.com/diyavolpasa/musavir-gundem/actions/workflows/release.yml/badge.svg)](https://github.com/diyavolpasa/musavir-gundem/actions/workflows/release.yml)

Yerel mali gündem ve kaynak takip uygulaması.

Arayüzün kullanımı ve bütün veri kaynaklarının kapsamı için
`KULLANIM_REHBERI.txt` dosyasına bakın.

Bu ilk geliştirme dilimi şunları içerir:

- kaynak ve çalıştırma kayıtları için SQLite altyapısı,
- kaynak bazında hata ve boş sonuç sağlık takibi,
- aynı gelişmeye ait farklı kaynak kayıtlarını birleştiren olay dizini ve 0–100 önem puanı,
- gizli bilgileri maskeleyen döngülü JSON logları,
- son çalıştırmaları gösteren yerel dashboard,
- normal gündemden bağımsız, geçmişi saklanan Google Trends İş ve Finans ekranı,
- destek amacıyla güvenli tanılama paketi üretimi,
- GİB duyuru, mevzuat, vergi takvimi, e-Belge, e-Defter ve e-Beyanname,
  Cumhurbaşkanlığı Mevzuat Bilgi Sistemi, KVKK, Ticaret Bakanlığı,
  ÇSGB Uluslararası İşgücü Genel Müdürlüğü, İŞKUR, KOSGEB, TÜBİTAK, VDK ve TBMM,
  T.C. Resmî Gazete, SGK,
  Hazine ve Maliye Bakanlığı, TCMB döviz kurları ve faiz oranları,
  TÜİK haber bültenleri ve yayın takvimi, TBB bankacılık istatistikleri,
  Strateji ve Bütçe Başkanlığı,
  Muhasebat Genel Müdürlüğü,
  KGK, TÜRMOB, İSMMMO, Ankara SMMMO ve MASAK için gerçek veri toplayıcıları.

## Normal kullanıcı kurulumu

`MusavirGundem-Kurulum.exe` dosyasını açıp ekrandaki **Evet** adımlarını
izleyin. Kurulan sürüm Python, pip veya ayrıca cloudflared kurulmasını istemez;
gerekli çalışma ortamı paketin içindedir. Başlat menüsüne ve isteğe bağlı olarak
masaüstüne kısayol eklenir.

Uygulama kendi masaüstü penceresinde açılır. İlk açılışta bu pencerede yönetici
hesabınızı oluşturun (en az 8 karakterli parola). Pencerenin X düğmesi uygulamayı
sistem tepsisine gizler; otomatik taramalar devam eder. Tepsi simgesindeki
**Paneli aç** pencereyi geri getirir, **Tamamen çık** uygulamayı durdurur.
Kısayola tekrar tıklamak da açık pencereyi öne getirir.

Kurulum, güncelleme ve başlangıç hataları kaydırılabilir bir Windows penceresinde
tam hata zinciri ve varsa son log kayıtlarıyla gösterilir. **Tümünü kopyala**
veya metni seçip **Ctrl+C** ile paylaşabilirsiniz; log dosyası oluşması gerekmez.
Yerel servis için başlangıç bekleme süresi 120 saniyedir. Servis erken durursa
bu süre beklenmeden hata gösterilir.

Cloudflare paylaşımı başlangıçta kapalıdır. Tepsi menüsünden **Dış paylaşımı aç /
kapat** seçeneğini kullanın. Bağlantı hazır olunca panoya kopyalanır; **Dış adresi
kopyala** ile tekrar alabilirsiniz. Paylaşımı kapatmak yerel taramaları durdurmaz.

Masaüstü arayüzü Microsoft Edge WebView2 Runtime kullanır. Eksikse kurulum ve
başlatıcı Microsoft'un resmi indirme sayfasına yönlendirir. Evergreen Runtime
kurulup uygulama yeniden açılmalıdır. Python paketin içindedir; WebView2 işletim
sistemi bileşenidir. Kaynak haber bağlantıları varsayılan tarayıcıda açılır.

Kaynak koddan aynı masaüstü arayüzünü açmak için `start-musavir.ps1` çalıştırın;
eski tarayıcı ve otomatik tünel akışı `start-musavir.ps1 -BrowserMode` ile kullanılabilir.

### Uygulama güncellemeleri

0.16.0 ve üzeri masaüstü sürümleri açılışta ve açık kaldığı sürece 6 saatte bir
GitHub'daki son kararlı sürümü kontrol eder. **Uygulama > Güncellemeleri kontrol et**
ile istediğiniz zaman kontrol edebilirsiniz. İnternet bağlantısı kesikse uygulama
çalışmaya devam eder; kontrol hataları loglanır.

Yeni sürüm bulunduğunda uygulama haber verir. Onaylarsanız kurulum dosyasını
indirir; yayımlanan SHA256 ve varsa GitHub dosya özeti ile doğrular, veritabanının
geri dönüş yedeğini oluşturur ve kurulum hazırlandıktan sonra kapanır. Kurulum
eski işlemin bitmesini bekler, program dosyasını değiştirir ve uygulamayı tekrar
açar. Kullanıcı verileri, filtreler ve ayarlar aynı veri klasöründe korunur.
Güncelleme sırasında açık Cloudflare paylaşımı kapanır; yeniden açmanız gerekir.

Bu özellik için 0.15.0 ve eski kurulumlardan bir kez 0.16.0 veya üstünü elle
yüklemek gerekir. Kaynak koddan çalışan geliştirme kopyası yeni sürümü haber
verebilir ama kodu veya Git çalışma ağacını otomatik değiştirmez. Uzaktaki
tarayıcı oturumları masaüstü kurulumunu başlatamaz. Depoya erişim public olmalıdır;
uygulama kullanıcıdan GitHub hesabı veya erişim anahtarı istemez.

Uygulama Windows **Ayarlar > Uygulamalar** bölümünden kaldırılabilir. Kaldırma
işlemi toplanan verileri ve kullanıcı ayarlarını korur. Bunlar
`%LOCALAPPDATA%\MusavirGundem` klasöründe tutulur.

## Geliştirme kurulumu

PowerShell'i proje klasöründe açın:

```powershell
Set-Location "C:\Users\Volkan ÇON\Documents\Codex\2026-10-13\i\musavir-gundem"
py -3.12 -m venv .venv
& ".\.venv\Scripts\python.exe" -m pip install -e ".[dev]"
$env:MUSAVIR_GUNDEM_DATA_DIR = "$PWD\.data"
& ".\.venv\Scripts\python.exe" -m app init-db
& ".\.venv\Scripts\python.exe" -m app demo
& ".\.venv\Scripts\python.exe" -m app collect gib_duyuru
& ".\.venv\Scripts\python.exe" -m app collect gib_mevzuat
& ".\.venv\Scripts\python.exe" -m app collect csgb_uigm
& ".\.venv\Scripts\python.exe" -m app collect iskur
& ".\.venv\Scripts\python.exe" -m app collect kosgeb
& ".\.venv\Scripts\python.exe" -m app collect tubitak
& ".\.venv\Scripts\python.exe" -m app collect sanayi_tesvik
& ".\.venv\Scripts\python.exe" -m app collect aym_norm
& ".\.venv\Scripts\python.exe" -m app collect danistay_vergi
& ".\.venv\Scripts\python.exe" -m app collect kalkinma_destek
& ".\.venv\Scripts\python.exe" -m app collect gnews
& ".\.venv\Scripts\python.exe" -m app collect meslek_medya
& ".\.venv\Scripts\python.exe" -m app collect ekonomi_basin
& ".\.venv\Scripts\python.exe" -m app collect vdk_dijital
& ".\.venv\Scripts\python.exe" -m app collect tbmm_teklif
& ".\.venv\Scripts\python.exe" -m app collect gib_takvim
& ".\.venv\Scripts\python.exe" -m app collect ebelge
& ".\.venv\Scripts\python.exe" -m app collect edefter
& ".\.venv\Scripts\python.exe" -m app collect ebeyan
& ".\.venv\Scripts\python.exe" -m app collect resmi_gazete
& ".\.venv\Scripts\python.exe" -m app collect sgk_duyuru
& ".\.venv\Scripts\python.exe" -m app collect hmb
& ".\.venv\Scripts\python.exe" -m app collect tcmb_kur
& ".\.venv\Scripts\python.exe" -m app collect tcmb_faiz
& ".\.venv\Scripts\python.exe" -m app collect tuik_bulten
& ".\.venv\Scripts\python.exe" -m app collect tuik_takvim
& ".\.venv\Scripts\python.exe" -m app collect sbb
& ".\.venv\Scripts\python.exe" -m app collect muhasebat
& ".\.venv\Scripts\python.exe" -m app collect kgk
& ".\.venv\Scripts\python.exe" -m app collect turmob
& ".\.venv\Scripts\python.exe" -m app collect ismmmo
& ".\.venv\Scripts\python.exe" -m app collect asmmmo
& ".\.venv\Scripts\python.exe" -m app collect masak
& ".\.venv\Scripts\python.exe" -m app collect-all
& ".\.venv\Scripts\python.exe" -m app trends-collect
& ".\.venv\Scripts\python.exe" -m app user-add volkan --role admin --display-name "Volkan"
& ".\.venv\Scripts\python.exe" -m app serve
```

Python 3.12 kurulu değilse önce `py install 3.12` komutunu çalıştırın. PowerShell'de
klasör içindeki bir programı çalıştırırken başına `& ".\` gelmesi gerekir; aksi halde
PowerShell `.venv` ifadesini bir modül adı gibi yorumlar.

Panel varsayılan olarak yalnızca `http://127.0.0.1:8765` adresinde açılır.

## Kullanıcı girişi

Uygulama, ilk kullanıcı oluşturulana kadar kayıtları açmaz ve kurulum ekranını
gösterir. Paketli sürümde ilk hesap yerel tarayıcıdaki kurulum ekranından
oluşturulur. Geliştirme kurulumunda alternatif olarak yukarıdaki `user-add`
komutu kullanılabilir; şifre komut satırında görünmeden iki kez sorulur ve en az
8 karakter olmalıdır.

Başkasına yalnızca kayıtları göstermek için salt okunur hesap oluşturabilirsiniz:

```powershell
$env:MUSAVIR_GUNDEM_DATA_DIR = "$PWD\.data"
& ".\.venv\Scripts\python.exe" -m app user-add misafir --role viewer --display-name "Misafir"
```

`admin` rolü manuel kaynak taraması ve yönetim işlemlerini çalıştırabilir;
`viewer` rolü kayıtları görebilir fakat bu işlemleri çalıştıramaz. Kullanıcıları
listelemek veya bir şifreyi değiştirmek için:

```powershell
& ".\.venv\Scripts\python.exe" -m app user-list
& ".\.venv\Scripts\python.exe" -m app user-password misafir
```

Şifre değiştirilince o kullanıcıya ait açık oturumlar kapatılır. Oturumlar 12 saat
sonra kendiliğinden sona erer. Parolalar düz metin olarak değil, salt eklenmiş
`scrypt` özeti olarak saklanır.

## Tek tıklamayla başlatma

Windows masaüstündeki **Müşavir Gündem Başlat** kısayolu, yerel uygulamayı ve
geçici Cloudflare bağlantısını birlikte başlatır. Oluşan dış adresi panoya
kopyalar ve varsayılan tarayıcıda açar. Başlatıcı penceresinde `ENTER` tuşuna
basıldığında başlatıcının açtığı işlemler durdurulur. Konsol çıktıları
`.data\launcher-logs` klasöründe tutulur.

## Dağıtım paketini yeniden üretme

Geliştirici ortamında `cloudflared.exe` kurulu ve geliştirme bağımlılıkları hazır
olduktan sonra:

```powershell
& ".\packaging\build-installer.ps1"
```

Komut, Python gerektirmeyen uygulama ve kurulum dosyalarını üretir; son kullanıcıya
verilecek dosyayı proje yanındaki `outputs\MusavirGundem-Kurulum.exe` yoluna,
SHA-256 özetini de aynı klasöre yazar.

Panel sayfaları:

- **Bugün:** İstanbul tarihine göre yalnızca bugünkü kayıtlar ve kaynak filtresi.
- **Tüm Kayıtlar:** Başlangıç/bitiş tarihi, hızlı tarih aralıkları, kaynak filtresi
  ve önem puanına göre sıralanan birleştirilmiş olaylar. Yönetici olayları Yeni,
  Görüldü, Önemli veya Atlandı olarak işaretleyebilir; iş akışı durumu ayrıca
  filtrelenebilir.
- **Arama:** Günlük gündem kaynaklarının başlık ve kısa açıklamalarında kelime,
  tarih ve kaynak bazında arama.
- **Google Trends:** İş ve Finans kategorisinin son görünümü, tarih arşivi ve
  kelime/ilgili arama geçmişi. Normal kaynaklardan bağımsızdır.
- **Veri Merkezi:** TCMB'nin güncel USD/EUR/GBP kurları ve faiz oranları ile
  TÜİK bülten ve TBB rapor geçmişi. TBB kayıtları kelime, dönem, kaynak ve rapor
  türüne göre filtrelenebilir; resmî PDF/Excel dosyaları doğrudan açılabilir.
  Destekleyici veriler Bugün ve Tüm Kayıtlar gündeminden ayrıdır.
- **Mali Takvim:** GİB'in bütün yıla ait beyan, ödeme, bildirim ve e-Defter
  yükümlülükleri; başlangıç/son tarih, devam durumu, yaklaşan son gün ve filtreler.
  Görsel aylık takvimden bir gün seçildiğinde o gün sona eren, devam eden ve
  daha sonra başlayacak süreçler öncelik sırasıyla gösterilir. TÜİK bülten
  planına bu sayfadaki ayrı bağlantıdan ulaşılır.
- **Kaynaklar:** Kaynak sağlığı, logolu kaynak kartları ve son çalıştırmalar.
- **Çalışmalar (yalnızca yönetici):** Kaynak taramalarının tarih, kaynak ve
  sonuç durumuna göre filtrelenebilen geçmişi; bulunan/yeni kayıt sayıları ve
  maskelenmiş hata ayrıntıları.
- **Veri Kalitesi (yalnızca yönetici):** Olası mükerrerler, şüpheli tarihler,
  eksik TBB rapor dosyaları ve isteğe bağlı canlı bağlantı kontrolü. Denetim
  hiçbir kaydı otomatik olarak silmez veya değiştirmez.
- **Bildirimler (yalnızca yönetici):** Uygulama geneli kaynak uyarıları, kaynak
  bazlı bildirim seçimi, SMTP e-postası ve zamanlanmış sabah gündem özeti.
- **Bakım (yalnızca yönetici):** Veritabanı yedekleri, geri yükleme, saklama
  politikaları ve Windows ile otomatik başlatma.

Tüm Kayıtlar ve Arama sayfalarındaki **CSV indir** ve **Excel indir** düğmeleri,
ekranda uygulanan tarih, kaynak, takvim ve arama filtresini korur. Ekran 250
kayıtla sınırlı olsa da dışa aktarma en fazla 10.000 eşleşmeyi içerir. CSV Türkçe
Excel ile uyumlu UTF-8 BOM ve noktalı virgül ayırıcıyla; Excel çıktısı ise tarih
hücreleri, filtre satırı, sabit başlık ve okunabilir sütun genişlikleriyle üretilir.

Bakım sayfasında elle yedek alınabilir, yedek indirilebilir veya geri
yüklenebilir. Geri yüklemeden hemen önce sistem otomatik bir geri dönüş yedeği
oluşturur. Varsayılan olarak her gece 03:30'da yedek alınır; son 14 yedek,
30 günlük döndürülmüş loglar ve 365 günlük Google Trends geçmişi korunur. Bu
sınırlar Bakım ekranından değiştirilebilir; Trends için `0` süresiz saklama
anlamına gelir.

Kurulu Windows sürümünde **Bakım → Masaüstü çalışma ayarları** bölümünden
uygulama oturum açılışında arka planda başlatılabilir. Bilgisayar kapalıyken son
7 gün içinde kaçırılan kaynak planları, uygulama yeniden açıldığında kaynak
başına en fazla bir kez telafi edilir. Daha önce hiç çalışmamış kaynaklar toplu
ilk açılış yükü oluşturmaması için bu işleme dahil edilmez.

Uygulama çalışırken Windows bildirim alanında bir simge gösterir. Simgeye çift
tıklamak yerel paneli açar. Sağ tık menüsünden panel açılabilir, güncel dış adres
panoya kopyalanabilir veya web sunucusu ve Cloudflare tüneli birlikte güvenli
şekilde kapatılabilir.

Kaynaklar sayfasındaki tarama menüsünde etkin kaynakların tamamı veya yalnızca
istenenler seçilip arka planda çalıştırılabilir. Aynı kaynak otomatik zamanlayıcı
tarafından zaten çalıştırılıyorsa ikinci bir kopya başlatılmaz.

Yönetici kendi tarama planlarını adlandırarak oluşturabilir. Gün grubu, dakika ve
saat düzeni (`8,12,17` veya `8-20/2`) belirlenir; plan istenen kaynak kartından
uygulanır. Kaynak ayrıca kapatılabilir veya yalnızca manuel çalışacak şekilde
ayarlanabilir. Bu tercihler SQLite veritabanında kalıcıdır; yeniden başlatmada
paketli kaynak kataloğu tarafından ezilmez ve çalışan zamanlayıcıya hemen uygulanır.

### Bildirim sistemi

Bir kaynak kendi hata eşiğine ulaştığında tek bir açık uyarı oluşturulur. Uyarı
uygulamanın bütün sayfalarında görünür; kaynak yeniden başarılı çalıştığında
otomatik çözülür. Kaynak kartındaki **Hata bildirimi açık** seçimi ile kaynaklar
ayrı ayrı kapsama alınabilir veya çıkarılabilir.

Yönetici **Bildirimler** sayfasından SMTP ve alıcı bilgilerini, e-posta
uyarılarını ve sabah özetini yönetir. SMTP parolası güvenlik nedeniyle SQLite
veritabanına yazılmaz. Windows kullanıcı ortam değişkeninde saklanır:

```powershell
[Environment]::SetEnvironmentVariable('MUSAVIR_GUNDEM_SMTP_PASSWORD', 'PAROLANIZ', 'User')
```

Değişken tanımlandıktan sonra uygulama yeniden başlatılmalıdır. E-posta
gönderim hataları veri toplama işini durdurmaz; deneme durumu Bildirimler
sayfasında ve uygulama logunda tutulur. Sabah özeti son 24 saatin en yüksek
puanlı olaylarını ve açık kaynak uyarılarını içerir.

### Olay birleştirme ve önem puanı

Yeni kayıtlar önce URL ile tekilleştirilir; ardından son günlerdeki olaylarla
tebliğ/kanun/karar numarası ve başlık benzerliği üzerinden eşleştirilir. Ham
kayıtlar silinmez. Olay kartı açıldığında bağlı bütün kaynak kayıtları ayrı
bağlantılar halinde görülebilir.

Puan 0–100 arasındadır ve kaynak önceliği, konu ilgisi, yaklaşan son tarih,
Google Trends sinyali ve aynı gelişmenin başka kaynaklarca teyit edilmesinden
oluşur. 70 ve üzeri **Önemli**, 40–69 **Gündemde**, altı **İzlemede** olarak
işaretlenir. Ağırlıklar `config/scoring.yaml`, konu sözlüğü ise
`config/keywords.yaml` dosyasındadır. Mevcut arşivi yeniden gruplamak için
`python -m app events-rebuild` komutu kullanılabilir.

### Kullanıcıya özel kayıtlı filtreler

**Bugün** ve **Tüm Kayıtlar** sayfalarında her kullanıcı mevcut kaynak, tarih ve
takvim seçimiyle birlikte iş akışı durumunu adlandırarak kaydedebilir. Filtreler
kullanıcıya özeldir; başka
hesaplar tarafından görülemez. İlk kaydedilen filtre otomatik olarak varsayılan
olur. Kullanıcı daha sonra başka bir filtreyi varsayılan yapabilir, mevcut bir
filtreyi aynı adla güncelleyebilir veya silebilir. Kayıtlı filtre sayısına uygulama
tarafından bir sınır konulmaz.

## Tanılama paketi

Yönetici, **Bakım → Tanılama paketini indir** düğmesiyle destek ZIP'ini doğrudan
arayüzden alabilir. Paket yalnızca en yeni 5 log dosyasının son 1 MB'lık kısmını
içerir ve indirildikten sonra sunucudaki geçici kopyası silinir.

```powershell
.venv\Scripts\python -m app diagnostics
```

Paket; uygulama sürümü, işletim sistemi bilgisi, veritabanı bütünlük sonucu,
kaynak sağlık durumu, son çalışmalar ve maskelenmiş logları içerir.
Veritabanının kendisi, kullanıcılar, e-posta adresleri, parolalar, oturum
bilgileri ve gizli ayarlar pakete alınmaz.

