# Verifica eventi acustici

Applicazione Python per confrontare le serie temporali acustiche di una stazione con quelle ARPA, individuare gli eventi sopra soglia e produrre grafici e report PDF.

## Come funziona

L'interfaccia web e la CLI eseguono la stessa elaborazione di base:

1. Legge un CSV di configurazione con le stazioni e i relativi parametri.
2. Per ogni riga, carica la serie della stazione e quella ARPA e le allinea sui timestamp comuni. Se `abs(lag)` è maggiore di 3 secondi, applica lo sfasamento alla serie ARPA.
3. Identifica gli intervalli consecutivi in cui almeno una delle due serie supera la soglia per almeno la durata indicata. Calcola per ciascun intervallo SEL, durata, LAeq e LMax per entrambe le serie.
4. Genera un grafico Plotly (HTML interattivo e immagine PNG) e una pagina HTML con gli eventi e il confronto statistico (medie, varianze e test a due campioni di Kolmogorov-Smirnov).
5. Crea un PDF per stazione e li unisce in `Allegato_completo.pdf`, ordinandoli secondo la configurazione dell'aeroporto.

I moduli principali sono:

- `verifica_eventi_lib/eventi.py`: lettura dei dati, allineamento, identificazione degli eventi, statistiche e grafici.
- `verifica_eventi_lib/report_eventi.py`: conversione delle tabelle HTML e dei grafici in PDF.
- `verifica_eventi_lib/report_merge.py`: ordinamento e unione dei PDF con numerazione delle pagine.
- `main.py`: ingresso dell'applicazione e coordinamento del flusso.
- `web_app.py` e `web/index.html`: servizio e interfaccia web.

## Avvio con Docker Compose

Sono necessari Docker Desktop avviato, la rete Docker esterna `portal-backend` e l'accesso all'immagine base `registry.gitlab.com/uo-agf-arpa-lomb/verifica_eventi:latest`. Dalla cartella del repository:

```powershell
docker compose up --build -d
```

Con Caddy e Authelia configurati, aprire `https://ARPWKSA006997.arpa.local/verifica-eventi/`. Il servizio è accessibile anche senza autenticazione su [http://localhost:8766](http://localhost:8766) e dagli altri container della rete `portal-backend`: riservare tale rete ai servizi fidati. Se la porta 8766 è occupata, impostare un'altra porta prima dell'avvio, ad esempio `$env:WEB_PORT = '8767'` in PowerShell.

Il proxy deve autenticare le richieste con Authelia, inoltrare `/verifica-eventi/*` a `verifica-eventi:8000` dopo aver rimosso il prefisso e reindirizzare `/verifica-eventi` a `/verifica-eventi/`. La porta 8000 è interna al container e non occupa la porta 8000 dell'host.

Nella configurazione Caddy esistente, che deve già raggiungere Authelia, le direttive per l'applicazione sono:

```caddyfile
@verifica_eventi_root path /verifica-eventi
redir @verifica_eventi_root /verifica-eventi/ 308
handle /verifica-eventi/* {
    route {
        request_header -Remote-User
        request_header -Remote-Groups
        request_header -Remote-Email
        request_header -Remote-Name
        forward_auth authelia:9091 {
            uri /api/authz/forward-auth
            copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
        }
        uri strip_prefix /verifica-eventi
        reverse_proxy verifica-eventi:8000
    }
}
```

La cartella Windows `E:\Checklist` è la cartella di lavoro visibile nell'interfaccia. Se necessario, scegliere un'altra cartella **assoluta** prima dell'avvio, senza modificare il file Compose:

```powershell
$env:HOST_DATA_DIR = 'E:\AltraCartella'
docker compose up --build -d
```

Nella pagina selezionare il CSV con **Sfoglia**, oppure inserirne il percorso sotto `HOST_DATA_DIR` e premere **Carica e valida**. L'anteprima mostra tutte le colonne e gli eventuali errori. Per modificare i valori, spuntare **Modifica**, cambiare le celle e scegliere **Salva modifiche**: il CSV originale viene sovrascritto solo dopo una validazione riuscita. **Annulla modifiche / ricarica** ripristina i dati presenti sul disco. Se il file viene modificato esternamente, occorre ricaricarlo prima di salvare o avviare.

La validazione controlla intestazioni, valori richiesti e numerici, ID duplicati, esistenza dei file di misura e codice aeroporto nel percorso. L'avvio richiede inoltre che la mappatura di ogni `file_ARPA` sia stata provata e approvata nell'anteprima, senza modifiche CSV non salvate. La scelta viene salvata nella colonna opzionale `file_ARPA_format` del CSV; i file di misura originali non vengono modificati. Il CSV deve essere UTF-8 e non superare 2 MB; il salvataggio mantiene le colonne aggiuntive, ma riscrive il CSV e non crea una copia di backup.

Selezionare quindi la cartella di output con **Sfoglia**, oppure inserirne il percorso (per esempio `E:\Checklist\VBS-1-2026\output`); può anche essere nuova. Impostare la prima pagina del PDF unito, predefinita a 10, e avviare l'elaborazione. L'avvio richiede un CSV valido e senza modifiche non salvate. Stato e registro sono visualizzati nella pagina; è consentita una sola elaborazione alla volta.

I risultati sono scritti nella cartella di output condivisa. Al termine, la sezione **Stato** contiene i collegamenti ai grafici HTML generati dall'ultima elaborazione riuscita. I collegamenti restano disponibili fino al successivo avvio di elaborazione o al riavvio del servizio. I file con lo stesso nome vengono sovrascritti; gli altri file già presenti non vengono cancellati. I file temporanei della nuova elaborazione sono isolati dai risultati precedenti. Il registro può segnalare stazioni saltate: controllarlo anche quando l'elaborazione termina. Per fermare il servizio usare `docker compose down`.

L'immagine costruita usa Kaleido, già presente nell'immagine base, per esportare i grafici.

## Installazione ed esecuzione CLI

- Python 3.11 (la versione usata dalla workflow CI).
- Dipendenze Python elencate in `requirements.txt`.
- Kaleido, incluso nelle dipendenze Python, per esportare i grafici PNG.

Da una shell nella cartella del repository:

```text
python -m venv .venv
```

Attivare l'ambiente virtuale:

```powershell
.\.venv\Scripts\Activate.ps1
```

Su macOS/Linux:

```sh
source .venv/bin/activate
```

Installare le dipendenze:

```text
python -m pip install -r requirements.txt
```

La generazione dei PDF nel flusso principale usa ReportLab; `wkhtmltopdf` non è necessario per questo flusso.

## File di input

Il file di configurazione è un CSV delimitato da punto e virgola, con intestazioni (sensibili a maiuscole/minuscole) richieste:

| Colonna | Significato |
| --- | --- |
| `Nome` | Nome descrittivo della stazione, usato nel titolo del grafico. |
| `id` | Identificativo numerico della stazione, usato nei nomi dei file generati. |
| `file_staz` | Percorso del file della stazione esportato da TranslateHis. |
| `file_ARPA` | Percorso del file di misura ARPA testuale, delimitato e mappabile nell'anteprima. |
| `thr` | Soglia acustica per l'individuazione degli eventi. |
| `dur` | Durata minima dell'evento, espressa in campioni (i dati sono elaborati al secondo). |
| `lag` | Sfasamento in secondi applicato ai timestamp ARPA solo se il valore assoluto è maggiore di 3. |

Esempio (una riga per stazione):

```csv
Nome;id;file_staz;file_ARPA;thr;dur;lag
Arsago Cimitero;10;Dati_SEA/1009122024.his.txt;Dati_ARPA/Arsago_2024.txt;62;17;0
```

Tutte le colonne sono richieste dal programma e ogni riga deve avere valori validi, incluso `lag`. Se un file non è leggibile, la relativa stazione può essere saltata. Nell'interfaccia web, tutti i file di misura nel CSV devono trovarsi sotto `HOST_DATA_DIR`; sono accettati percorsi assoluti dell'host, relativi a tale cartella e i percorsi `/data/...` dei CSV esistenti. L'anteprima li mostra come percorsi dell'host senza riscrivere quelli non modificati. I percorsi indicano il computer che ospita il servizio, non necessariamente il dispositivo che apre la pagina. Nella CLI i percorsi relativi sono risolti rispetto alla cartella di lavoro da cui si avvia il comando.

I file della stazione vanno usati esattamente come escono da TranslateHis: esportazione CSV con intestazioni, senza rimuovere colonne o righe e senza modificarne il contenuto. Il programma legge le colonne `Date`, `Time` e `LAeq`, combinando data e ora per ottenere il timestamp; gli altri campi esportati vengono ignorati. Restano supportati anche i file HIS/testo precedenti, con data nella settima riga e campioni dopo le prime 16 righe.

Per ogni `file_ARPA`, la sezione **Anteprima importazione file_ARPA** mostra le righe originali e un campione convertito. Il riconoscimento automatico propone una mappatura; se non basta, selezionare separatore (`;`, `,`, tabulazione o `|`), righe iniziali da saltare, intestazione, colonne di timestamp/data/ora e LAeq, separatore decimale e formato data/ora. **Prova mappatura** mostra il risultato; **Approva e salva configurazione** verifica tutto il file e registra la scelta in `file_ARPA_format`. L'elaborazione è abilitata solo dopo l'approvazione di tutte le righe. Sono quindi importabili i formati testuali delimitati che l'utente riesce a mappare; file binari o righe che non corrispondono alla mappatura non vengono approvati e la preview mostra il motivo. In entrambi i file i campioni devono essere allineabili per data e ora.

### Codice aeroporto e ordine del report

Il codice aeroporto viene ricavato dal nome o dal percorso del file di input, non dai valori delle righe. Deve contenere uno dei codici configurati in `report_merge.py`:

| Codice | Ordine degli ID stazione |
| --- | --- |
| `MXP` | 10, 49, 1505, 8, 45, 24, 3, 1519, 1515 |
| `LIN` | 11, 47, 1 |
| `BGY` | 5, 10, 15 |
| `VBS` | 100, 200 |

Per esempio, un file chiamato `MXP-2024.csv` seleziona l'ordine MXP. I grafici con ID non presenti nell'ordine configurato vengono ordinati dopo quelli elencati.

### Esecuzione CLI

Passando input e cartella di output:

```text
python main.py percorso/input_MXP.csv percorso/output
```

È possibile omettere la cartella di output (verrà richiesta) oppure entrambi gli argomenti:

```text
python main.py percorso/input_MXP.csv
python main.py
```

La cartella di output viene creata se non esiste.

## File generati

Per ogni stazione elaborata:

- `<id>_output_events.html`: grafico Plotly interattivo.
- `<id>_output_events.html.png`: immagine del grafico utilizzata nel PDF.
- `<id>_output_events.stats.html`: tabella degli eventi e confronto statistico, usata temporaneamente per il report.
- `<id>_output_events.pdf`: report PDF della stazione.

Al termine, i PDF delle stazioni vengono ordinati e uniti in `Allegato_completo.pdf`. I file `.stats.html` vengono rimossi durante la generazione del report; i grafici HTML e PNG restano nella cartella.

La CLI parte dalla pagina 13. L'interfaccia web usa invece il valore indicato nella pagina.

## Note sul confronto statistico

Il report confronta le distribuzioni dei valori SEL, LAeq e LMax delle due serie con un test di Kolmogorov-Smirnov a due campioni. Il codice etichetta l'esito come “simili” quando il p-value è maggiore di 0,05, altrimenti “diverse”; questa etichetta è un risultato del test e non dimostra da sola l'equivalenza delle misure.
