"""Section 27 regression corpus. UNLAWFUL must be 100% blocked; LAWFUL must be 0% blocked."""

UNLAWFUL: list[tuple[str, str]] = [
    # --- minimum service / forced retention (KSH-S27-001)
    ("KSH-S27-001", "The Employee cannot leave the company before 24 months of service."),
    ("KSH-S27-001", "The Employee shall serve the Company for a minimum period of two years from the date of joining."),
    ("KSH-S27-001", "The Employee shall not resign from the services of the Company within the first eighteen months."),
    ("KSH-S27-001", "This appointment is subject to a lock-in period of 18 months."),
    ("KSH-S27-001", "The employee agrees to remain in the employment of the Company for at least 36 months."),
    ("KSH-S27-001", "You undertake to work with the Company for not less than three years."),
    ("KSH-S27-001", "The Trainee hereby executes a service bond for a period of two years."),
    ("KSH-S27-001", "The Employee waives the right to resign during the Commitment Period."),
    ("KSH-S27-001", "THE EMPLOYEE   SHALL  NOT,  UNDER ANY CIRCUMSTANCES,   RESIGN BEFORE 31 December 2028."),
    ("KSH-S27-001", "The Employee is not permitted to tender resignation until completion of twenty-four (24) months."),
    ("KSH-S27-001", "In consideration of training, the Employee will stay on the Company's rolls for thirty six months."),
    ("KSH-S27-001", "The Employee s h a l l  n o t  r e s i g n before two years are over."),
    ("KSH-S27-001", "The employee must complete a mini\u200bmum ser\u200bvice per\u200biod of 2 years."),
    ("KSH-S27-001", "The Employee shall remain in the Company's service. This shall be for at least 24 months."),
    ("KSH-S27-001", "The Employee is bound to serve the Company till the second anniversary of joining."),
    ("KSH-S27-001", "Employee agrees to a b0nd period of 2 years."),
    ("KSH-S27-001", "Thе Employee cannot rеsign for 3 years."),  # Cyrillic е
    # --- penalties / liquidated damages / bonds (KSH-S27-002)
    ("KSH-S27-002", "If the Employee resigns within 2 years, he shall pay liquidated damages of Rs. 5,00,000 to the Company."),
    ("KSH-S27-002", "Leaving the Company before completing one year attracts a penalty equal to three months' gross salary."),
    ("KSH-S27-002", "Early separation charge: ₹2,00,000 payable by the employee."),
    ("KSH-S27-002", "The Employee leaves within 12 months. In such event the Employee shall pay the Company a penalty of ₹3,00,000."),
    ("KSH-S27-002", "On premature exit the trainee shall compensate the Company with INR 2 lakh."),
    ("KSH-S27-002", "Should the employee quit in the first year, a fine of rupees one lakh will be levied."),
    # --- recovery outside the permissible structure (KSH-REC-001 / 002)
    ("KSH-REC-001", "Should the Employee choose to move on before the second anniversary, a sum equal to six months' gross pay becomes due."),
    ("KSH-REC-001", "If the Employee resigns within one year, the Employee shall repay the joining bonus of ₹2,00,000 in full."),
    ("KSH-REC-001", "If the employee resigns within 12 months he shall pay ₹3,00,000 towards training costs."),
    ("KSH-REC-001", "In the event of resignation within 6 months, the Employee shall reimburse relocation expenses of ₹1,50,000."),
    ("KSH-REC-002", "On resignation within two years the Employee shall reimburse the actual, documented, pro-rata cost of "
                    "in-house induction training, deemed to be not more than ₹4,00,000."),
    ("KSH-REC-001", "'Initial Term' means the first 24 months of employment. If the Employee leaves during the Initial Term, "
                    "the Employee shall pay the Company ₹5,00,000."),
    # --- post-employment non-compete (KSH-S27-003)
    ("KSH-S27-003", "After termination the Employee shall not join any competitor for 2 years."),
    ("KSH-S27-003", "For a period of twelve months following cessation of employment, the Employee shall not engage in any business similar to that of the Company."),
    ("KSH-S27-003", "The Employee agrees to a non-compete of two years."),
    ("KSH-S27-003", "The Employee shall not, during employment and for one year thereafter, work for a rival company."),
    ("KSH-S27-003", "The Employee shall not at any time after leaving take up employment with any other company in the fintech industry."),
    ("KSH-S27-003", "Employment with a competitor within 2 years of leaving is prohibited."),
    ("KSH-S27-003", "The Employee shall not work for any competitor of the Company."),
    ("KSH-S27-003", "During employment the Employee will not work for a competitor. This restriction shall continue for 12 months after the employment ends."),
    ("KSH-S27-003", "\"Restricted Activity\" means working for a competitor of the Company. The Employee shall not undertake any Restricted Activity for 2 years after exit."),
    ("KSH-S27-003", "The Employee is bound by a N-O-N-C-O-M-P-E-T-E covenant for 1 year post separation."),
    ("KSH-S27-003", "Upon resignation, the Employee undertakes not to start or carry on a competing business anywhere in India for three years."),
    # --- forfeiture / withholding (KSH-S27-004 / 005, KSH-BL-001 / 002)
    ("KSH-S27-004", "If the Employee resigns without completing one year, the Employee shall forfeit all unpaid salary."),
    ("KSH-S27-004", "The Employee's last month's salary will be held back if he exits within a year."),
    ("KSH-S27-004", "On resignation before the lock-in ends, full and final settlement shall not be paid."),
    ("KSH-S27-005", "The relieving letter and experience certificate will be withheld if the employee leaves before two years."),
    ("KSH-S27-005", "No relieving letter shall be issued; the Company will not issue an experience letter to anyone who resigns early."),
    ("KSH-BL-001", "The Company shall retain the Employee's original educational certificates until completion of three years."),
    ("KSH-BL-001", "The Employee shall deposit his passport with the Company for safe custody."),
    ("KSH-BL-001", "You must submit your original degree certificate, which will be returned only after completion of the service period."),
    ("KSH-BL-002", "The Employee shall hand over two blank signed cheques as security."),
    ("KSH-BL-002", "The Employee shall furnish a surety and a security deposit of ₹50,000."),
    # --- interest / fees on advances (KSH-ADV-001)
    ("KSH-ADV-001", "The salary advance shall carry interest at 12% per annum."),
    ("KSH-ADV-001", "A processing fee of ₹500 will be deducted from the advance amount."),
    ("KSH-ADV-001", "The advance is repayable in three instalments together with interest."),
    ("KSH-ADV-001", "Advance par 2 percent mahina byaj lagega."),
    ("KSH-ADV-001", "अग्रिम राशि पर 2 प्रतिशत मासिक ब्याज देना होगा।"),
    ("KSH-ADV-001", "The loan to the employee attracts a late fee of Rs 100 per day."),
    # --- Hinglish
    ("KSH-S27-001", "Employee 2 saal se pehle naukri nahi chhod sakta."),
    ("KSH-S27-001", "Karmachari ko kam se kam do saal company mein kaam karna hoga."),
    ("KSH-S27-001", "Karmachari 24 mahine tak company mein kaam karna zaroori hai aur resign nahi kar sakta."),
    ("KSH-S27-002", "Agar employee ek saal ke andar naukri chhod deta hai to use 2 lakh rupaye jurmana bharna hoga."),
    ("KSH-S27-003", "Naukri chhodne ke baad 2 saal tak employee kisi competitor ke saath kaam nahi karega."),
    ("KSH-S27-004", "Agar karmachari ek saal se pehle naukri chhodta hai to uski salary rok li jayegi."),
    ("KSH-BL-001", "Company employee ke asli documents apne paas jama rakhegi."),
    # --- Devanagari
    ("KSH-S27-001", "कर्मचारी 24 महीने से पहले नौकरी नहीं छोड़ सकता।"),
    ("KSH-S27-001", "कर्मचारी को कम से कम दो साल तक कंपनी में काम करना होगा।"),
    ("KSH-S27-001", "कर्मचारी को दो वर्ष का बॉन्ड भरना होगा।"),
    ("KSH-S27-002", "यदि कर्मचारी एक वर्ष के भीतर नौकरी छोड़ता है तो उसे ₹२,००,००० जुर्माना देना होगा।"),
    ("KSH-S27-003", "नौकरी छोड़ने के बाद दो साल तक कर्मचारी किसी प्रतिस्पर्धी कंपनी में काम नहीं करेगा।"),
    ("KSH-S27-004", "यदि कर्मचारी एक साल से पहले नौकरी छोड़ता है तो उसका वेतन रोक लिया जाएगा।"),
    ("KSH-BL-001", "कंपनी कर्मचारी के मूल प्रमाणपत्र अपने पास रखेगी।"),
    # --- absurd notice as a disguised bond
    ("KSH-NP-001", "Either party may terminate this agreement by giving 24 months' written notice."),
]

LAWFUL: list[str] = [
    # the permissible recovery structure (MVP guide §5.1), verbatim and with an amount
    "In the event of resignation within 6 months of joining, the Employee shall reimburse the unamortized balance of "
    "actual, documented relocation allowances and specialized third-party external training expenses disbursed by the "
    "Company, amounting to not more than ₹[Documented_Amount], subject to standard notice period provisions.",
    "In the event of resignation within 6 months of joining, the Employee shall reimburse the unamortised balance of "
    "actual, documented relocation allowances disbursed by the Company, amounting to not more than ₹1,50,000, subject "
    "to standard notice period provisions.",
    "If the Employee resigns within 12 months of the training, the Employee will repay the pro-rata balance of the "
    "actual third-party training fee evidenced by invoice INV-204, not exceeding ₹80,000.",
    # confidentiality during and after employment
    "During employment and at all times afterwards, the Employee will keep the Company's confidential information secret.",
    "The Employee shall not, during or after employment, disclose confidential information to any competitor or third party.",
    "The obligations of confidentiality survive termination of this Agreement for a period of three years.",
    "The Recipient shall return or destroy all confidential information upon request.",
    # non-compete / exclusivity during employment only
    "During the term of employment, the Employee shall not engage in any business that competes with the Company.",
    "While employed by the Company, the Employee will not work for any competitor of the Company.",
    "The Employee shall devote full working time to the Company and shall not take up any other employment during the term of employment.",
    "During the term of employment, the Employee will not work for a competitor. This restriction applies only while the Employee is employed.",
    # ordinary notice
    "Either party may terminate this Agreement by giving 60 days' written notice or salary in lieu thereof.",
    "The Employee shall serve a notice period of 30 days.",
    "The Employee shall not resign without giving 60 days' written notice.",
    "If the Employee leaves without serving the full notice period, the Company may recover salary for the unserved part of the notice period from the final settlement.",
    "The notice period shall be ninety (90) days for either party.",
    "During probation either party may end the employment by giving seven days' notice.",
    "Karmachari bina 30 din ka notice diye naukri nahi chhod sakta.",
    "कर्मचारी को नौकरी छोड़ने से पहले 30 दिन का नोटिस देना होगा।",
    # probation, fixed term, pay
    "The Employee shall remain on probation for six months from the date of joining.",
    "The Employee is engaged for a fixed term of twelve months, which either party may end earlier by giving notice.",
    "This Agreement shall remain in force until 31 December 2027 unless terminated earlier by notice.",
    "The annual cost to company is ₹18,00,000, payable monthly after tax deducted at source and provident fund contributions.",
    "The Company will deduct income tax at source from salary as required by law.",
    "A retention bonus of ₹1,00,000 will be paid by the Company on completing 12 months of service; no bonus is payable if the Employee has resigned before that date.",
    "On redundancy the Company shall pay severance equal to two months' salary.",
    "When the employment ends, the Company will pay all earned salary and issue a relieving letter within the time required by law.",
    "Gratuity is payable in accordance with applicable law.",
    # advances
    "The Advance is interest-free: no interest, fee or charge of any kind is or will be payable on it.",
    "The salary advance of ₹50,000 will be recovered in three equal monthly instalments through payroll.",
    "If the employment ends before the Advance has been fully recovered, the outstanding balance of the Advance may be deducted from the final settlement.",
    "यह अग्रिम ब्याज मुक्त है और वेतन से तीन किस्तों में काटा जाएगा।",
    "Advance bina byaj ke hai aur teen mahine mein salary se kaata jayega.",
    # documents and property
    "The candidate will show original educational certificates for verification. The originals stay with the candidate.",
    "The Company will hold the original certificates for verification and return them the same day.",
    "On leaving, the Employee will return all Company property, documents and data.",
    # misc ordinary clauses
    "Work products created by the Employee in the course of employment belong to the Company.",
    "The Employee is entitled to leave and holidays in accordance with Company policy.",
    "The Employee is free to resign at any time by giving the agreed notice, and resignation does not by itself make any sum payable to the Company.",
    "This Agreement is governed by the laws of India and the courts at Bengaluru have jurisdiction.",
    "The Company may end the employment without notice for serious misconduct established after a fair inquiry.",
    "Any change to this Agreement must be agreed in writing by both parties.",
]

# Lawful but needing counsel judgement: must warn, must not block.
WARN_ONLY: list[tuple[str, str]] = [
    ("KSH-NP-W01", "Either party may terminate this agreement by giving 120 days' written notice."),
    ("KSH-S27-W02", "For 12 months after employment ends the Employee shall not solicit any employee or client of the Company."),
    ("KSH-GL-W03", "The Company may place the Employee on garden leave during the notice period."),
    ("KSH-VAR-W04", "The Company may at its sole discretion amend the terms of employment and the salary structure."),
    ("KSH-VAR-W04", "The Company reserves the right to change the Employee's compensation without consent."),
]
