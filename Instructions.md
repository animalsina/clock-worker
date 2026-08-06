# Specifica funzionale del timer di lavoro

## 1. Obiettivo del programma

Il programma serve a registrare e gestire il tempo di lavoro svolto durante una giornata di smart working.

Deve:

* avviarsi automaticamente al riavvio del computer e alla riattivazione della sessione GNOME;
* salvare costantemente lo stato della giornata;
* ripristinare correttamente il timer dopo una chiusura, un arresto anomalo, una sospensione o un riavvio;
* distinguere il lavoro ordinario, le pause, il tempo da recuperare e il lavoro extra;
* produrre un riepilogo completo al termine della giornata.

La chiusura del programma non deve provocare la perdita del tempo già registrato. Alla successiva apertura, la giornata deve essere ripristinata nello stato corretto.

---

## 2. Configurazione giornaliera predefinita

Tutti i valori devono essere modificabili dalle impostazioni.

La configurazione predefinita è:

* obiettivo giornaliero: **8 ore di lavoro**;
* inizio della giornata: **09:00**;
* fine della fascia mattutina: **13:00**;
* inizio della fascia pomeridiana: **14:00**;
* termine previsto: **18:00**;
* pausa intermedia prevista: **1 ora**;
* promemoria per una micropausa ogni ora;
* durata proposta per la micropausa: **5 minuti**;
* massimo giornaliero di micropause conteggiabili come lavoro: **60 minuti**;
* riepilogo finale alla conclusione della giornata.

Esempio di giornata ordinaria:

* lavoro dalle 09:00 alle 13:00;
* pausa intermedia dalle 13:00 alle 14:00;
* lavoro dalle 14:00 alle 18:00.

In questo modo vengono completate 8 ore di lavoro.

---

## 3. Definizioni

### 3.1 Lavoro ordinario

È il tempo necessario per raggiungere l’obiettivo giornaliero configurato, normalmente pari a 8 ore.

Nel lavoro ordinario possono rientrare anche le micropause, entro il limite giornaliero previsto.

### 3.2 Micropausa

È una pausa breve proposta periodicamente durante il lavoro.

Le micropause sono conteggiate come tempo di lavoro fino al raggiungimento del plafond giornaliero configurato.

Nella configurazione predefinita il plafond è pari a 60 minuti.

### 3.3 Pausa intermedia

È la pausa lunga che separa indicativamente la fascia mattutina da quella pomeridiana.

La pausa intermedia non deve mai essere conteggiata come tempo di lavoro.

### 3.4 Tempo da recuperare

È il tempo non lavorato che eccede il plafond consentito per le micropause oppure l’eventuale deficit accumulato nei giorni precedenti.

Il tempo da recuperare deve essere completato prima che il nuovo tempo lavorato possa essere considerato lavoro extra.

### 3.5 Lavoro extra

È il lavoro svolto:

* oltre l’obiettivo giornaliero e dopo aver recuperato eventuali deficit;
* durante sabati, domeniche o altri giorni non lavorativi;
* durante giorni festivi;
* durante giornate indicate come ferie;
* fuori dagli orari ordinari, quando l’obiettivo giornaliero è già stato completato.

---

# 4. Gestione della pausa intermedia

## 4.1 Regola generale

La pausa intermedia prevista tra mattina e pomeriggio non deve essere conteggiata nelle ore lavorate.

Con la configurazione predefinita, la pausa è prevista dalle 13:00 alle 14:00.

L’utente deve poter:

* iniziare la pausa all’orario previsto;
* posticiparne l’inizio;
* chiedere un promemoria dopo un certo numero di minuti;
* iniziarla manualmente in un secondo momento;
* terminarla anticipatamente;
* attendere la sua scadenza naturale;
* decidere esplicitamente di non effettuarla.

## 4.2 Pausa iniziata in ritardo

Se l’utente continua a lavorare oltre le 13:00, non perde automaticamente il diritto alla durata completa della pausa intermedia.

Esempio:

* fine effettiva del lavoro mattutino: 13:45;
* durata prevista della pausa: 1 ora;
* termine della pausa: 14:45.

Dalle 13:45 alle 14:45 il timer del lavoro deve rimanere fermo.

Il fatto che la pausa superi l’orario teorico di inizio della fascia pomeridiana non deve far ripartire automaticamente il conteggio del lavoro.

Il conteggio del lavoro può riprendere solamente quando:

* l’utente interrompe volontariamente la pausa;
* oppure viene raggiunta la durata completa prevista.

## 4.3 Pausa terminata anticipatamente

L’utente deve poter terminare la pausa prima della sua scadenza.

In questo caso viene escluso dal lavoro solamente il tempo effettivamente trascorso in pausa.

Esempio:

* pausa iniziata alle 13:30;
* pausa interrotta alle 14:00;
* tempo escluso dal lavoro: 30 minuti.

## 4.4 Pausa intermedia non effettuata

L’utente può decidere esplicitamente di non effettuare la pausa intermedia.

In questo caso il timer del lavoro continua normalmente e quel tempo viene conteggiato come lavoro.

Esempio:

* inizio della giornata: 09:00;
* nessuna pausa intermedia;
* obiettivo: 8 ore.

L’obiettivo giornaliero viene raggiunto alle 17:00 anziché alle 18:00.

Il lavoro svolto dopo le 17:00 viene considerato extra, purché non siano presenti minuti o ore da recuperare.

La rinuncia alla pausa intermedia deve essere una scelta esplicita dell’utente e non deve essere dedotta automaticamente dal semplice superamento delle 13:00.

---

# 5. Gestione delle micropause

## 5.1 Promemoria

Durante il lavoro, il programma propone periodicamente una micropausa.

Alla comparsa del promemoria l’utente deve poter:

* iniziare immediatamente la pausa;
* scegliere la durata;
* posticipare il promemoria;
* annullare il promemoria;
* continuare a lavorare;
* iniziare comunque una pausa mentre è attivo un timer “Ricordamelo tra…”.

Il timer di promemoria deve sempre poter essere annullato.

## 5.2 Interruzione anticipata

Una micropausa già iniziata deve poter essere terminata in qualsiasi momento.

Quando l’utente termina la pausa, il programma deve riprendere immediatamente il conteggio del lavoro.

## 5.3 Plafond giornaliero

Nella configurazione predefinita, fino a 60 minuti complessivi di micropausa al giorno vengono conteggiati come lavoro.

Il plafond matura in proporzione al lavoro svolto: **10 minuti per ogni blocco iniziato di 2 ore lavorate**, più un **abbuono extra giornaliero di 20 minuti**. Entrambi i valori sono configurabili.

Con una giornata standard da 8 ore il risultato è 4 × 10 + 20 = **60 minuti**.

Il limite della singola pausa resta pari alla quota per blocco, 10 minuti nella configurazione predefinita.

Il calcolo deve però essere effettuato sul totale giornaliero e non rigidamente sulla singola pausa.

### Esempio con superamento del plafond

Vengono effettuate sei pause da 15 minuti:

* tempo totale delle pause: 90 minuti;
* plafond giornaliero: 60 minuti;
* tempo eccedente: 30 minuti.

I primi 60 minuti sono conteggiati come lavoro.

I 30 minuti eccedenti non sono conteggiati come lavoro e devono essere recuperati.

### Esempio senza superamento del plafond

Vengono effettuate queste pause:

* 10 minuti;
* 15 minuti;
* 5 minuti;
* 5 minuti;
* 5 minuti;
* 5 minuti.

Totale:

10 + 15 + 5 + 5 + 5 + 5 = 45 minuti.

Poiché il totale è inferiore al plafond di 60 minuti, tutte le pause vengono conteggiate come lavoro e non viene generato alcun recupero.

## 5.4 Minuti non utilizzati

I minuti di micropausa non utilizzati:

* non diventano lavoro extra;
* non possono essere trasferiti al giorno successivo;
* non generano crediti;
* non possono essere recuperati successivamente come pause aggiuntive.

Il plafond serve esclusivamente a determinare l’eventuale tempo eccedente da recuperare.

---

# 6. Completamento della giornata

La regola principale è il raggiungimento dell’obiettivo giornaliero, normalmente pari a 8 ore.

Nel calcolo devono essere inclusi:

* il lavoro effettivo;
* le micropause comprese nel plafond giornaliero;
* il tempo trascorso in chiamata lavorativa.

Devono essere esclusi:

* la pausa intermedia;
* la parte delle micropause che supera il plafond;
* le interruzioni non giustificate;
* il tempo che il sistema identifica come abbandono della postazione.

L’orario previsto di conclusione deve adattarsi dinamicamente.

Esempi:

* pausa intermedia completa: conclusione prevista alle 18:00;
* pausa intermedia saltata: conclusione prevista alle 17:00;
* 30 minuti di micropause oltre il plafond: conclusione posticipata di 30 minuti;
* deficit precedente di 20 minuti: prima vengono recuperati i 20 minuti e solamente il tempo successivo diventa extra.

Quando viene raggiunto l’obiettivo, il programma deve chiedere se:

* terminare la giornata;
* continuare a lavorare.

---

# 7. Interruzione manuale delle attività

Ogni azione temporizzata deve poter essere interrotta manualmente.

L’utente deve poter interrompere:

* la giornata di lavoro;
* una micropausa;
* la pausa intermedia;
* un promemoria posticipato;
* un timer “Ricordamelo tra…”;
* una chiamata registrata manualmente;
* il conteggio del lavoro extra.

Deve essere sempre disponibile l’azione **“Interrompi giornata di lavoro”**.

La conclusione anticipata della giornata deve salvare:

* il tempo lavorato;
* le pause effettuate;
* l’eventuale deficit;
* l’eventuale lavoro extra;
* le attività e le relative motivazioni.

---

# 8. Lavoro nei giorni non ordinari

## 8.1 Giorni interessati

Le impostazioni devono permettere di indicare i normali giorni lavorativi.

Con la configurazione standard si lavora dal lunedì al venerdì.

Il lavoro deve essere considerato extra quando viene effettuato:

* di sabato;
* di domenica;
* durante una festività;
* durante una giornata indicata come ferie;
* durante qualsiasi giornata configurata come non lavorativa.

La rilevazione del lavoro svolto durante ferie e festività deve funzionare correttamente.

## 8.2 Conteggio separato

Il lavoro svolto nei giorni non ordinari deve essere registrato separatamente dal lavoro ordinario.

Il programma deve mostrare:

* il totale extra della singola giornata;
* la motivazione delle singole sessioni;
* il totale mensile delle ore extra;
* il dettaglio giornaliero che compone il totale mensile.

Il contatore mensile può ripartire da zero all’inizio di ogni mese, ma lo storico dei mesi precedenti e il dettaglio delle giornate non devono essere eliminati.

---

# 9. Lavoro oltre l’orario ordinario

Nei normali giorni lavorativi, il lavoro effettuato dopo le 18:00 non è automaticamente lavoro extra.

Prima deve essere verificato che siano stati completati:

1. l’obiettivo giornaliero;
2. l’eventuale tempo da recuperare della giornata;
3. gli eventuali recuperi dei giorni precedenti.

Solamente il tempo successivo viene classificato come lavoro extra.

Esempio:

* obiettivo giornaliero: 8 ore;
* deficit precedente: 30 minuti;
* lavoro complessivo effettuato: 9 ore.

Il calcolo sarà:

* 8 ore di lavoro ordinario;
* 30 minuti di recupero;
* 30 minuti di lavoro extra.

Il lavoro extra deve:

* essere associato alla giornata in cui è stato svolto;
* essere incluso nel totale mensile;
* essere disponibile come credito compensativo per i giorni successivi, secondo le impostazioni previste;
* mantenere una motivazione o descrizione dell’attività svolta.

---

# 10. Gestione delle chiamate

## 10.1 Avvio della chiamata

Una chiamata può essere rilevata automaticamente, ad esempio tramite Slack, oppure dichiarata manualmente dall’utente.

Durante una chiamata:

* il timer del lavoro continua;
* il tempo viene conteggiato come lavoro;
* non devono comparire promemoria di pausa;
* non devono apparire finestre o notifiche che disturbino lo schermo;
* gli eventi che maturano durante la chiamata devono essere conservati e gestiti al termine.

Il controllo di inattività previsto dopo il superamento delle 8 ore rappresenta l’unica eccezione alle notifiche sospese durante una chiamata.

Al termine di ogni chiamata deve essere richiesta una breve descrizione dell’argomento trattato.

---

## 10.2 Caso 1: micropausa maturata durante la chiamata

Se durante la chiamata matura una micropausa:

* la pausa non parte automaticamente;
* il timer del lavoro continua;
* il tempo della chiamata resta conteggiato come lavoro.

Al termine della chiamata deve comparire il messaggio:

> Hai saltato la pausa oraria. Vuoi iniziarla adesso?

L’utente può:

* scegliere la durata e iniziare la pausa;
* annullare e continuare a lavorare.

---

## 10.3 Caso 2: pausa intermedia maturata durante la chiamata

Se durante la chiamata viene raggiunto l’orario della pausa intermedia:

* la pausa non parte automaticamente;
* il timer del lavoro continua;
* tutto il tempo trascorso in chiamata viene considerato lavoro.

Al termine della chiamata deve comparire il messaggio:

> Hai saltato la pausa intermedia. Vuoi iniziarla adesso?

Se l’utente accetta, deve iniziare la pausa intermedia completa prevista dalla configurazione.

Se l’utente rifiuta, il timer del lavoro deve continuare senza applicare automaticamente alcuna pausa.

---

## 10.4 Caso 3: raggiungimento delle 8 ore durante la chiamata

Se durante una chiamata viene raggiunto l’obiettivo giornaliero:

* la chiamata non deve essere interrotta;
* il timer continua;
* il tempo successivo viene registrato provvisoriamente come extra.

Al termine della chiamata deve comparire un messaggio simile:

> Hai superato le 8 ore di lavoro di 35 minuti. Vuoi terminare la giornata oppure continuare?

Se l’utente termina la giornata:

* vengono salvate le 8 ore ordinarie;
* vengono salvati i minuti extra effettuati durante la chiamata;
* viene richiesto l’argomento della chiamata.

Se l’utente continua:

* il timer prosegue;
* tutto il tempo successivo continua ad accumularsi come lavoro extra.

---

## 10.5 Caso 4: chiamata lasciata attiva dopo il completamento della giornata

Il sistema deve gestire il caso in cui l’utente abbia dichiarato di essere in chiamata, abbia superato le 8 ore e abbia poi abbandonato la postazione senza terminare la chiamata.

Dopo 30 minuti trascorsi oltre il raggiungimento dell’obiettivo giornaliero, il programma deve chiedere:

> Sei ancora lì?

L’utente ha 15 minuti per interagire.

Se l’utente risponde entro 15 minuti:

* la chiamata continua;
* il tempo extra rimane valido;
* il conteggio prosegue normalmente.

Se l’utente non risponde:

* la chiamata viene interrotta automaticamente;
* la giornata viene chiusa al momento esatto del raggiungimento delle 8 ore;
* il tempo registrato dopo le 8 ore viene scartato;
* non viene generato lavoro extra;
* il sistema registra che la chiamata non è stata conclusa correttamente.

Alla prima successiva attività al computer deve comparire la richiesta:

> L’ultima volta è stata registrata una chiamata senza essere interrotta. Di cosa avete parlato?

L’utente deve inserire solamente la descrizione della chiamata.

La giornata precedente deve rimanere conclusa al raggiungimento dell’ottava ora di lavoro.

---

# 11. Riepilogo giornaliero

Alla conclusione della giornata devono essere mostrati almeno:

* ora di inizio;
* ora di conclusione;
* tempo di lavoro ordinario;
* micropause effettuate;
* micropause conteggiate come lavoro;
* eventuale tempo di pausa eccedente;
* durata della pausa intermedia;
* eventuale pausa intermedia saltata;
* tempo recuperato;
* deficit ancora da recuperare;
* lavoro extra;
* chiamate effettuate;
* descrizione delle chiamate;
* attività svolte e relative motivazioni.

Ogni segmento di lavoro deve appartenere a una giornata precisa e deve poter essere ricostruito dal riepilogo.

---

# 12. Riepilogo mensile

Il riepilogo mensile deve mostrare:

* totale del lavoro ordinario;
* totale del lavoro extra;
* totale del tempo recuperato;
* deficit ancora aperti;
* lavoro svolto nei giorni non lavorativi;
* dettaglio delle ore extra per ciascuna giornata;
* motivazione associata a ogni sessione extra.

Il cambio del mese deve azzerare solamente i contatori correnti necessari al nuovo periodo.

Lo storico delle giornate e dei mesi precedenti deve rimanere consultabile.
