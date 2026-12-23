import streamlit as st
import os, csv
from aliasLLM import ask_ollama

# W1: 別名對齊（grounded alias resolution）。
# DB 尚未建置時靜默降級，確保同仁既有的關鍵字流程永遠可用。
try:
    from core.resolve import resolve_target, total_activities
    from core.vocab import extract_name_candidates
    from core import db as _db
    _RESOLVE_OK = os.path.exists(_db.DB_PATH)
except Exception:
    _RESOLVE_OK = False

# command: streamlit run step1_arrange.py

# -----------------------
# Setting
# -----------------------
inp_folder = './mono10-50'
#inp_folder = '/home/cclee/DBAASP/mono10-50aa_new' #loacl testing
op_folder = './output_csv'






# -----------------------------
# Core filtering function
# -----------------------------
def csvfilter(inp_folder, kw_list):
    all_results=[]
    dbid_d, seq_d , sid = {},{}, 0
    gram_add = gram_minus = gram_both =0
    d_filter=('','NA','na','-',None) #dosage information
    try:
        fli = [f for f in os.listdir(inp_folder) if f.endswith('.csv')] #print(len(fli)) #18460
        #fli = ('DBAASPR_2229.csv', 'DBAASPR_2261.csv', 'DBAASPR_22431.csv', 'DBAASPR_19645.csv', 'DBAASPR_13887.csv')

        for csvf in fli :
            dbid=csvf.split('.')[0]   
            with open(inp_folder+'/'+csvf, newline="") as f:
                switch=row_cunt=0
                reader = csv.reader(f)
                for row in reader:
                    row_cunt+=1

                    if row[0].startswith("Target Group"):        
                        gram = row[1]
                    if row[0].startswith("DBAAS"):
                        #DBAASPS_12001,"3,5 Bis-(Me)Tol",lkkklkclckllkkll,,16,,,,,
                        seq = row[2]
                    if row[0] == 'InterPro':
                        switch = 1
                        bs_row = row_cunt
                        

                    if (switch==1) and (row_cunt >= bs_row+3):

                       
                        # if row[0]=='': #display False in UI is weird. replace by if text=='':
                        text = row[0].lower()
                        if text=='':
                            switch=0 #double confirm
                            break

                        found = any(kw in text for kw in kw_list)            
                        if found: #if key word in text:
                            if row[1] in d_filter or row[2] in d_filter or row[3] in d_filter:
                                continue
                        
                            row.insert(0, dbid)
                            row.insert(0, seq)
                            row.append(gram)
                            
                            #['DBAASPR_8', 'KVvvKWVvKvVK', 'Acinetobacter baumannii ATCC 19606', 'MIC', '>100', 'µM', '', '', '', 'LBB', '1E6', '','Gram+, Gram-']
                            if len(row) != 13:
                                #print('len(row) != 13', row)
                                continue

                            #counting                    
                            if dbid not in dbid_d: 
                                dbid_d[dbid]=None
                                # 1 seq may have multi dbid_d ex: KAaaKWAaKaAK with 'DBAASPR_38' & 'DBAASPR_74'
                            if seq not in seq_d: 
                                sid+=1
                                seq_d[seq]=sid
                                row.insert(0, seq_d[seq])                            
                            else:
                                row.insert(0, seq_d[seq])
                            if 'Gram+' in gram: gram_add+=1
                            if 'Gram-' in gram: gram_minus+=1
                            if ('Gram+' in gram) and ('Gram-' in gram): gram_both+=1
                            all_results.append(row)

                        
        #print('gram+, gram-, gram_both', gram_add , gram_minus , gram_both)
        return ( all_results, seq_d, (gram_add, gram_minus, gram_both) )

    except Exception as e:
        return str(e)


# -----------------------------
# Streamlit UI
# -----------------------------
st.title("DBAASP data arranger")



st.markdown(
    '<span style="color:orange; font-size:22px; font-weight:bold;">< step 1 ></span> '
    '<span style="font-size:18px;">Output file name</span>',
    unsafe_allow_html=True
)
output_filename = st.text_input("(e.g. result)", "result")

st.markdown(
    '<span style="color:orange; font-size:22px; font-weight:bold;">< step 2 (optional)></span> '
    '<span style="font-size:18px;">Search alias names for biological term</span>',
    unsafe_allow_html=True
)
alias_input = st.text_input("(e.g. Candida albicans) this step help you define the target keywords", "")


# Initialize session state so alias_search & filter_result stay independent
if "alias_result" not in st.session_state:
    st.session_state.alias_result = None


if "resolved" not in st.session_state:
    st.session_state.resolved = None


def _ground(term):
    """先直接對齊資料庫；命中不足時才請 LLM 展開別名，再把別名逐一對齊。

    關鍵：LLM 產生的別名不會直接拿去查詢，一律要先通過 resolve_target
    比對到 target_vocab 裡真實存在的字串，否則就是靜默回傳空結果。
    """
    steps = []
    hits = resolve_target(term, limit=12)
    steps.append(("直接對齊資料庫", term, len(hits)))

    if len(hits) < 3:                       # 命中太少，才動用 LLM
        raw = ask_ollama(term) or ""
        aliases = [a for a in extract_name_candidates(raw, limit=6)
                   if a.lower() != "none"]
        steps.append(("LLM 展開別名", ", ".join(aliases) or "（無）", 0))
        seen = {h.vocab_id for h in hits}
        for a in aliases:
            got = [m for m in resolve_target(a, limit=8)
                   if m.vocab_id not in seen]
            seen.update(m.vocab_id for m in got)
            hits.extend(got)
            steps.append((f"對齊別名「{a}」", a, len(got)))
        hits.sort(key=lambda m: (-m.score, -m.n_activities))
    return hits[:15], steps


# Button 1:
if st.button("Alias_Searching"):
    if not alias_input:
        st.error("Please enter a biological term.")
    elif _RESOLVE_OK:
        with st.spinner("對齊資料庫詞彙中…"):
            st.session_state.resolved = _ground(alias_input)
        st.session_state.alias_result = None
    else:
        st.session_state.alias_result = ask_ollama(alias_input)
        st.session_state.resolved = None

# Display space 1
st.subheader("Alias Result")
if st.session_state.resolved is not None:
    hits, steps = st.session_state.resolved
    with st.expander("對齊過程", expanded=False):
        for label, detail, n in steps:
            st.write(f"- **{label}**：`{detail}` → {n} 筆命中")
    if not hits:
        st.warning("資料庫中查無可信對應。請改用學名（例如 "
                   "Staphylococcus aureus），或確認該 target 確實收錄於 DBAASP。")
    else:
        st.success(f"對齊到 {len(hits)} 個資料庫實際存在的 target，"
                   f"共 {total_activities(hits):,} 筆 assay 資料")
        st.dataframe(
            [{"Target (資料庫原字串)": m.species_display,
              "assay 筆數": m.n_activities,
              "類別": m.kind,
              "相似度": round(m.score, 3),
              "來源": m.via} for m in hits],
            use_container_width=True, hide_index=True)
        st.caption("把下面這行貼到 step 3 即可依這些 target 篩選：")
        st.code(",".join(m.species_display for m in hits), language=None)
elif st.session_state.alias_result is not None:
    st.write(st.session_state.alias_result)
else:
    st.write("No alias result yet.")


st.markdown(
    '<span style="color:orange; font-size:22px; font-weight:bold;">< step 3 ></span> '
    '<span style="font-size:18px;">Enter keywords (comma separated)</span>',
    unsafe_allow_html=True
)
keywords_input = st.text_input("(e.g. fumigatus,fumigata,fumigatum )", 
                               "")
# Convert to list
kw_list = tuple(kw.strip().lower() for kw in keywords_input.split(",") if kw)


# Run button
if st.button("Data Filtering"):
    # Check if directory exists
    if not os.path.exists(inp_folder):
        st.error(f"Directory not found: {inp_folder}")
        st.stop()
    
    # Optional: check if it's actually a directory
    if not os.path.isdir(inp_folder):
        st.error(f"Path exists but is not a directory: {inp_folder}")
        st.stop()
    
    # If everything is OK
    st.success("Datasource folder (mono10-50aa) exists. Proceeding with data filtering...")
    
    if not output_filename:
        st.error("Please enter output_filename.")
    elif not kw_list:
        st.error("Please enter at least one keyword of Target Species.")
    else:

        # Run filter     
        opli = csvfilter(inp_folder, kw_list)  
        all_result_list = opli[0]
        data_am = len(all_result_list)
        seq_am = len(opli[1])
        gram_plus, gram_minus, gram_both = int(opli[2][0]),int(opli[2][1]),int(opli[2][2])

        if isinstance(data_am, int):

            header = [
                'Seq_ID','Seq','DB_ID','Target Species', 'Activity Measure', 'Activity',
                'Unit', 'pH', 'Ionic Strength mM', 'Salt Type',
                'Medium', 'CFU', 'Note','Gram'
            ]

            with open(f'{op_folder}/{output_filename}.csv', "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows(all_result_list)

            st.success(f"Filtering and saveing complete! get {seq_am} unique sequence, {data_am} total data.")
            st.success(f"Including {gram_plus} gram+ data, {gram_minus} gram- data, {gram_both} both gram+&gram- data.")

        else:
            st.error("Error")
