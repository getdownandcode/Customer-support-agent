import React from 'react';

export function Meta({ fields }) {
  return <dl className="admin-meta">{fields.filter(Boolean).map(([label, value]) =>
    <div className="admin-meta__group" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}
