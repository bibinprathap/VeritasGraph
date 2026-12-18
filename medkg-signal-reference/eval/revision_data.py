"""First-day features. IDs, outcomes and APACHE data never enter the design matrix."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from physionet2012_loader import LAB_VARS, VITAL_VARS

DATA = Path(__file__).resolve().parents[1] / 'data'
DAY = 1440
VITALS = ['heartrate', 'temperature', 'respiration', 'sao2', 'systemicsystolic',
          'systemicdiastolic', 'systemicmean']
LABS = ['potassium', 'sodium', 'glucose', 'chloride', 'creatinine', 'BUN', 'Hgb',
        'calcium', 'Hct', 'bicarbonate', 'platelets x 1000', 'WBC x 1000', 'RBC',
        'MCV', 'MCHC', 'MCH', 'RDW', 'anion gap', 'MPV', 'magnesium', 'lactate',
        'albumin', 'phosphate', 'total bilirubin']


@dataclass
class Cohort:
    ids: np.ndarray
    y: np.ndarray
    static: np.ndarray
    vitals: np.ndarray
    labs: np.ndarray
    observed: np.ndarray
    phenotype: np.ndarray
    apache: np.ndarray | None = None


def assemble(patient, events, vitals, labs, hr, spo2, apache=None):
    events = events[events.minute.between(0, DAY) & np.isfinite(events.value)]
    stats = events.groupby(['id', 'variable']).value.agg(['count', 'min', 'max', 'mean', 'std'])
    wide = stats.unstack().reindex(patient.index)

    def block(names):
        return wide.reindex(columns=pd.MultiIndex.from_product([stats.columns, names])).to_numpy(float)

    presence = wide['count'].reindex(columns=labs).notna().to_numpy(float)
    indicators = np.column_stack([wide['max'][hr] > 100, wide['min'][hr] < 60,
                                  wide['min'][spo2] < 90]).astype(float)
    if not patient.index.is_unique or not patient.y.isin([0, 1]).all():
        raise ValueError('Invalid identifiers or outcomes')
    return Cohort(patient.index.to_numpy(), patient.y.to_numpy(int),
                  patient[['age', 'male']].to_numpy(float), block(vitals), block(labs),
                  presence, indicators, apache)


def physionet():
    root = DATA / 'physionet2012'
    patients, rows = [], []
    variables = set(VITAL_VARS + LAB_VARS)
    for part in 'ab':
        outcome = pd.read_csv(root / f'Outcomes-{part}.txt')
        for record, death in zip(outcome.RecordID, outcome['In-hospital_death']):
            static = {'Age': np.nan, 'Gender': np.nan}
            with (root / f'set-{part}' / f'{record}.txt').open() as stream:
                next(stream)
                for line in stream:
                    time, name, raw = line.strip().split(',')
                    hour, minute = map(int, time.split(':'))
                    offset = hour * 60 + minute
                    if not 0 <= offset <= DAY or float(raw) == -1:
                        continue
                    if name in static and offset == 0:
                        static[name] = float(raw)
                    elif name in variables:
                        rows.append((record, offset, name, float(raw)))
            patients.append((record, death, static['Age'], static['Gender']))
    patient = pd.DataFrame(patients, columns=['id', 'y', 'age', 'male']).set_index('id')
    events = pd.DataFrame(rows, columns=['id', 'minute', 'variable', 'value'])
    return assemble(patient, events, VITAL_VARS, LAB_VARS, 'HR', 'SaO2')


def select_patients(p):
    valid = (p.hospitaldischargestatus.isin(['Alive', 'Expired']) & p.uniquepid.notna()
             & (p.unitdischargeoffset > DAY) & (p.hospitaldischargeoffset > DAY)
             & (p.unitvisitnumber == 1))
    return p[valid].sort_values('patientunitstayid').drop_duplicates('uniquepid')


def iva(frame, index):
    rows = frame[frame.apacheversion == 'IVa'].set_index('patientunitstayid')
    if not rows.index.is_unique:
        raise ValueError('Duplicate APACHE IVa stays')
    p = pd.to_numeric(rows.predictedhospitalmortality, errors='coerce').reindex(index)
    return p.where(p.between(0, 1)).to_numpy(float)


def eicu():
    def read(name, columns):
        return pd.read_csv(DATA / 'eicu_demo' / f'{name}.csv.gz', usecols=columns)

    key = 'patientunitstayid'
    p = select_patients(read('patient', [key, 'uniquepid', 'age', 'gender', 'unitvisitnumber',
                                        'unitdischargeoffset', 'hospitaldischargeoffset',
                                        'hospitaldischargestatus'])).set_index(key)
    patient = pd.DataFrame({'age': pd.to_numeric(p.age.replace('> 89', '90'), errors='coerce'),
                            'male': p.gender.map({'Male': 1, 'Female': 0}),
                            'y': p.hospitaldischargestatus == 'Expired'})
    v = read('vitalPeriodic', [key, 'observationoffset', *VITALS])
    v = v[v[key].isin(p.index) & v.observationoffset.between(0, DAY)]
    v = v.melt(id_vars=[key, 'observationoffset']).dropna().rename(columns={'observationoffset': 'minute'})
    lab = read('lab', [key, 'labresultoffset', 'labresultrevisedoffset', 'labname', 'labresult'])
    lab = lab[lab.labname.isin(LABS) & lab[key].isin(p.index) & lab.labresultoffset.between(0, DAY)
              & lab.labresultrevisedoffset.between(0, DAY)]
    lab = lab.rename(columns={'labresultrevisedoffset': 'minute', 'labname': 'variable', 'labresult': 'value'})
    events = pd.concat([v, lab], join='inner', ignore_index=True).rename(columns={key: 'id'})
    apache = iva(read('apachePatientResult', [key, 'apacheversion', 'predictedhospitalmortality']), p.index)
    return assemble(patient, events, VITALS, LABS, 'heartrate', 'sao2', apache)