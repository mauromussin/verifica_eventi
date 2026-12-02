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

Sono necessari Docker Desktop avviato, la rete Docker esterna `portal-backend` e l'accesso a Docker Hub per l'immagine base `python:3.11-slim-bookworm`. Dalla cartella del repository:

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

L'immagine è autonoma: parte da `python:3.11-slim-bookworm` e installa `requirements.txt`, che include Kaleido per esportare i grafici.

## CI/CD e deploy su Portainer CE (GitOps polling)

Nessun deploy parte al push, e non servono webhook né runner self-hosted.

- **Build** (`.github/workflows/build-image.yml`): a ogni push su `main` (esclusi `compose.portainer.yaml` e i `.md`) pubblica `ghcr.io/mauromussin/verifica_eventi:sha-<commit completo>` con le label OCI (`org.opencontainers.image.revision` = commit). Non esiste il tag `latest`. Digest e tag sono nel riepilogo del run.
- **Promozione** (`.github/workflows/promote-image.yml`, solo manuale): richiede l'approvazione dell'environment `production`, verifica che l'immagine esista su GHCR, poi apre una pull request che cambia solo la riga `image:` di `compose.portainer.yaml`. Il commit contiene `[skip ci]` e, essendo creato con `GITHUB_TOKEN`, non avvia altri workflow.
- **Portainer** (2.45.4 LTS CE) tracca `compose.portainer.yaml` su `main`. Dopo il merge della PR rileva il nuovo commit al polling successivo ed esegue `docker compose up -d`: il container viene ricreato perché il tag è cambiato. Se `main` riceve commit che non cambiano il tag, `up -d` non modifica nulla.

### Prerequisiti GitHub

1. Settings → Actions → General → *Workflow permissions*: abilitare *Allow GitHub Actions to create and approve pull requests*.
2. Environment `production`: *Required reviewers*.
3. Se sulla PR sono richiesti controlli di stato, ricordare che le PR create con `GITHUB_TOKEN` non li avviano: usare un'eccezione per `deploy/*` o l'approvazione di un revisore.

### Prerequisiti GHCR

Se il package è privato: in Portainer, *Registries → Add registry → GitHub/Custom* con `ghcr.io`, un utente e un PAT con solo `read:packages`; selezionare quel registry nello stack. Se è pubblico, non serve nulla.

### Configurazione di Portainer

1. Prima di creare lo stack, eseguire almeno una promozione e fare il merge, così `compose.portainer.yaml` contiene un tag reale (il valore iniziale è un segnaposto).
2. *Stacks → Add stack → Git Repository*: Source/credenziali del repository, *Repository reference* `refs/heads/main`, *Compose path* `compose.portainer.yaml`.
3. *GitOps updates* attivo, meccanismo **Polling**, *Fetch interval* ad esempio 5 minuti (è il ritardo massimo di aggiornamento).
4. **Lasciare disattivati** *Re-pull image* e *Force redeployment* (non servono: il tag cambia a ogni promozione).
5. Variabili d'ambiente opzionali `HOST_DATA_DIR` e `WEB_PORT`: restano ai valori predefiniti del Compose (`E:\Checklist`, 8766).

### Procedura di promozione

1. Verificare che il run di *Build image* sul commit desiderato sia terminato.
2. *Actions → Promote image → Run workflow*, indicando lo SHA del commit; approvare l'environment `production`.
3. Rivedere ed eseguire il merge della PR `deploy: sha-<sha>`.
4. Attendere il polling di Portainer ed eseguire la verifica post-deployment.

### Verifica post-deployment

Sull'host (PowerShell), sostituendo `<sha>` con lo SHA completo promosso:

```powershell
# Container in esecuzione, immagine e revisione
$c = docker ps --filter "label=com.docker.compose.service=verifica_eventi" --format "{{.Names}}"
docker inspect $c --format "{{.Config.Image}}  rev={{index .Config.Labels \"org.opencontainers.image.revision\"}}  started={{.State.StartedAt}}  status={{.State.Status}}"

# Digest locale confrontabile con quello nella PR / nel riepilogo della build
docker image inspect (docker inspect $c --format "{{.Image}}") --format "{{.RepoDigests}}"

# Risposta del servizio
curl.exe -s -o NUL -w "%{http_code}\n" http://localhost:8766/
```

Esito corretto: `Config.Image` termina con `:sha-<sha>`, `rev` è uguale a `<sha>`, il digest coincide con quello della PR, lo stato è `running` e HTTP risponde `200`. In Portainer, *Stacks → verifica_eventi* mostra il commit distribuito e l'immagine del container. Se il tag non è ancora quello atteso, il polling non è ancora avvenuto: attendere l'intervallo o controllare i log di Portainer.

### Rollback

1. Trovare lo SHA della versione precedente: `git log --oneline -- compose.portainer.yaml` (commit `deploy: sha-…`).
2. Lanciare *Promote image* con quello SHA, approvare, fare il merge della PR. Portainer ridistribuisce al polling successivo.
3. In alternativa, creare con `git revert` una PR che annulla il commit `deploy:` e fare il merge.
4. Eseguire la verifica post-deployment. Il rollback richiede che l'immagine precedente sia ancora presente su GHCR (non eliminare i vecchi tag).

### Limitazioni

- Il deploy avviene entro l'intervallo di polling dopo il merge, non subito.
- L'immagine parte da `python:3.11-slim-bookworm` su Docker Hub (tag mobile per le patch di Python e Debian): il tag `sha-` identifica il codice, mentre il digest registrato nella PR identifica il contenuto esatto dell'immagine.
- Il polling reagisce a qualunque commit sul branch tracciato, non solo al cambio del tag.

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
